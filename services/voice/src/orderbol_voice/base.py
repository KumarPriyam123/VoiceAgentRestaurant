"""What every guest call does, whichever pipeline speaks: the recording notice and
consent, audio segments with playback reports, the call's limits, and its record in core.

Consent (I7): the recording notice is audio segment 0. Until the browser reports it
played to the end, no guest audio is used, nothing reaches core's transcript and
nothing is recorded. Pipelines start their work in ``_on_consented``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Coroutine, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Protocol

from fastapi import WebSocketDisconnect
from opentelemetry import trace
from pydantic import ValidationError

from orderbol_voice.audio import FRAME_MS, SAMPLE_RATE, ms_of
from orderbol_voice.clients import CallsClient, ServiceError
from orderbol_voice.engines import EngineError, Tts
from orderbol_voice.protocol import (
    CLIENT_MESSAGE,
    MAX_TEXT_FRAME,
    ClientMessage,
    Contact,
    End,
    Playback,
)
from pycommon import tracing

log = logging.getLogger("orderbol.voice")

NOTICE_PLAYED = 0.9  # share of the notice that must have played to count as heard
NOTICE_TIMEOUT_S = 60.0

AgentState = Literal["notice", "listening", "thinking", "speaking", "ended"]
EndReason = Literal["guest", "hangup", "idle", "max_length", "error", "server"]


LineKind = Literal["browser", "phone"]


class CallSocket(Protocol):
    """What a call needs of its connection: a browser's WebSocket, or a phone line that
    behaves like one (``phone.PhoneSocket``)."""

    async def accept(self) -> None: ...

    async def receive(self) -> MutableMapping[str, Any]: ...

    async def send_json(self, data: Any) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...

    async def close(self, code: int = 1000) -> None: ...


@dataclass
class Segment:
    """One audio segment sent to the browser, and how much of it was played."""

    seq: int
    turn: int | None
    kind: str
    text: str
    duration_ms: float
    owner: object = None
    played_ms: float = 0.0
    state: Literal["sent", "started", "done", "stopped"] = "sent"

    @property
    def open(self) -> bool:
        return self.state in ("sent", "started")


@dataclass(frozen=True)
class CallLimits:
    max_call_s: float
    idle_s: float
    retention_days: int


class BaseCall:
    pipeline: ClassVar[str]
    notice: ClassVar[str]
    max_text_frame: ClassVar[int] = MAX_TEXT_FRAME

    def __init__(
        self,
        ws: CallSocket,
        *,
        tts: Tts,
        calls: CallsClient,
        limits: CallLimits,
        channel: str,
        table_number: int | None,
        script_id: str | None = None,
        line: LineKind = "browser",
    ) -> None:
        self.ws = ws
        self.tts = tts
        self.calls = calls
        self.limits = limits
        self.channel = channel
        self.table_number = table_number
        self.script_id = script_id
        self.line = line
        self.call_id = ""
        self.thread_id = ""
        self._loop = asyncio.get_running_loop()
        self._t0 = self._loop.time()
        self._send_lock = asyncio.Lock()
        self._segments: dict[int, Segment] = {}
        self._seq = 0
        self._background: set[asyncio.Task[Any]] = set()
        self._playback = asyncio.Event()
        self._ended = asyncio.Event()
        self._end_reason: EndReason = "server"
        self._consented = False
        self._last_activity = 0.0
        self._placed = False
        self._handoff = False
        self._cart_id: str | None = None
        self._order_id: str | None = None  # set while the last thing done was to place it
        self._phone_hash: str | None = None
        self._masked_phone: str | None = None
        self.tts_chars = 0
        self.stats: dict[str, int] = {}

    # ---------- what a pipeline fills in ----------

    def _jobs(self) -> Sequence[Coroutine[Any, Any, None]]:
        """The pipeline's own long-running tasks; if one fails, the call ends."""
        raise NotImplementedError

    async def _on_audio(self, data: bytes) -> None:
        raise NotImplementedError

    async def _on_message(self, message: ClientMessage) -> None:
        """A control message other than ``playback`` and ``end``."""
        raise NotImplementedError

    async def _before_consent(self) -> bool:
        """Get ready to store data; False means the guest's data is not recorded."""
        return False

    def _on_contact_saved(self, phone_hash: str) -> None:
        """Called once a consented WhatsApp number has been stored in core."""

    @property
    def consented(self) -> bool:
        """The guest heard the notice, so the call has a transcript."""
        return self._consented

    async def _on_consented(self) -> None:
        raise NotImplementedError

    def _segment_created(self, segment: Segment) -> None:
        """A segment exists; its header has not been sent yet."""

    async def _segment_sent(self, segment: Segment, pcm: bytes) -> None:
        pass

    def _segment_reported(self, segment: Segment) -> None:
        """The browser reported playback of a segment other than the notice."""

    def _busy(self) -> bool:
        """Something is being said or worked on: the idle limit does not run."""
        raise NotImplementedError

    async def _cleanup(self) -> None:
        """Stop the pipeline and store what is left, before the call's end is stored."""

    async def _end_fields(self) -> dict[str, Any]:
        """Pipeline-specific fields for core's end-of-call record."""
        return {}

    # ---------- helpers ----------

    def now_ms(self) -> float:
        return (self._loop.time() - self._t0) * 1000

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    def end(self, reason: EndReason) -> None:
        if not self._ended.is_set():
            self._end_reason = reason
            self._ended.set()

    async def _send(self, message: dict[str, Any]) -> None:
        async with self._send_lock:
            await self._send_unlocked(message)

    async def _send_unlocked(self, message: dict[str, Any]) -> None:
        try:
            await self.ws.send_json(message)
        except (WebSocketDisconnect, RuntimeError, OSError):
            self.end("hangup")

    async def _state(self, state: AgentState) -> None:
        await self._send({"type": "agent_state", "state": state})

    async def _synthesize(self, text: str) -> bytes:
        self.tts_chars += len(text)
        with tracing.span("text-to-speech", {"engine": self.tts.name, "characters": len(text)}):
            return await self.tts.synthesize(text)

    async def _emit_segment(
        self, turn: int | None, kind: str, text: str, pcm: bytes, owner: object
    ) -> Segment:
        async with self._send_lock:
            segment = Segment(self._seq, turn, kind, text, ms_of(len(pcm)), owner)
            self._seq += 1
            self._segments[segment.seq] = segment
            self._segment_created(segment)
            header = {
                "type": "audio",
                "seq": segment.seq,
                "turn": turn,
                "kind": kind,
                "text": text,
                "duration_ms": round(segment.duration_ms, 1),
                "bytes": len(pcm),
            }
            await self._send_unlocked(header)
            try:
                await self.ws.send_bytes(pcm)
            except (WebSocketDisconnect, RuntimeError, OSError):
                self.end("hangup")
        await self._segment_sent(segment, pcm)
        return segment

    async def _send_segment(
        self, turn: int | None, kind: str, text: str, pcm: bytes, owner: object = None
    ) -> Segment:
        # Shielded: a cancelled reply never leaves a header without its audio.
        return await asyncio.shield(self._emit_segment(turn, kind, text, pcm, owner))

    # ---------- the call ----------

    async def run(self) -> EndReason:
        await self.ws.accept()
        try:
            self.call_id = await self.calls.create(
                pipeline=self.pipeline,
                channel=self.channel,
                table_number=self.table_number,
                script_id=self.script_id,
                line=self.line,
            )
        except ServiceError:
            log.exception("could not create the call")
            await self._send({"type": "error", "code": "CALL_FAILED"})
            await self._close(1011)
            return "error"
        self.thread_id = f"call:{self.call_id}"
        # The WebSocket's span lasts as long as the call: it is the call's span.
        tracing.set_call_id(self.call_id)
        trace.get_current_span().set_attributes(
            {tracing.LANGFUSE_ROOT: f"call, pipeline {self.pipeline}", "channel": self.channel}
        )
        await self._send(
            {
                "type": "session",
                "call_id": self.call_id,
                "pipeline": self.pipeline,
                "sample_rate": SAMPLE_RATE,
                "frame_ms": FRAME_MS,
                "max_call_s": self.limits.max_call_s,
            }
        )
        tasks: list[asyncio.Task[Any]] = []
        try:
            notice = self.notice.format(days=self.limits.retention_days)
            pcm = await self._synthesize(notice)
            await self._state("notice")
            await self._send_segment(None, "notice", notice, pcm)
            tasks = [
                asyncio.create_task(coro)
                for coro in (self._receive(), *self._jobs(), self._watch())
            ]
            ended = asyncio.create_task(self._ended.wait())
            done, _ = await asyncio.wait([ended, *tasks], return_when=asyncio.FIRST_COMPLETED)
            ended.cancel()
            for task in done:
                if task is not ended and not task.cancelled() and task.exception() is not None:
                    log.error(
                        "call task failed",
                        exc_info=task.exception(),
                        extra={"call_id": self.call_id},
                    )
                    self.end("error")
        except EngineError:
            log.exception("text-to-speech failed for the notice", extra={"call_id": self.call_id})
            self.end("error")
        finally:
            for task in [*tasks, *self._background]:
                task.cancel()
            await asyncio.gather(*tasks, *self._background, return_exceptions=True)
            await self._finish()
        return self._end_reason

    async def _finish(self) -> None:
        reason = self._end_reason
        await self._cleanup()
        if self._placed:
            outcome = "placed"
        elif self._handoff:
            outcome = "handoff"
        else:
            outcome = {
                "error": "error",
                "idle": "timeout",
                "max_length": "timeout",
                "hangup": "hangup",
            }.get(reason, "no_order")
        trace.get_current_span().set_attributes({"outcome": outcome, "end_reason": reason})
        fields: dict[str, Any] = {
            "recording_path": None,
            "cost_estimate_paise": None,
            "usage": None,
            **await self._end_fields(),
        }
        try:
            await self.calls.end(self.call_id, outcome=outcome, cart_id=self._cart_id, **fields)
        except ServiceError:
            log.exception("could not end the call", extra={"call_id": self.call_id})
        await self._send({"type": "ended", "reason": reason, "outcome": outcome})
        await self._close(1000)
        log.info(
            "call ended",
            extra={
                "call_id": self.call_id,
                "pipeline": self.pipeline,
                "reason": reason,
                "outcome": outcome,
                **self.stats,
            },
        )

    async def _close(self, code: int) -> None:
        with contextlib.suppress(Exception):
            await self.ws.close(code)

    # ---------- inbound ----------

    async def _receive(self) -> None:
        while True:
            message = await self.ws.receive()
            if message["type"] == "websocket.disconnect":
                self.end("hangup")
                return
            data = message.get("bytes")
            if data is not None:
                await self._on_audio(data)
                continue
            text = message.get("text")
            if text is not None:
                await self._on_control(text)

    async def _on_control(self, text: str) -> None:
        if len(text) > self.max_text_frame:
            await self._send({"type": "error", "code": "BAD_MESSAGE"})
            return
        try:
            message = CLIENT_MESSAGE.validate_json(text)
        except ValidationError:
            await self._send({"type": "error", "code": "BAD_MESSAGE"})
            return
        if isinstance(message, Playback):
            await self._on_playback(message)
        elif isinstance(message, End):
            self.end("guest")
        elif isinstance(message, Contact):
            await self._on_contact(message)
        else:
            await self._on_message(message)

    async def _on_contact(self, message: Contact) -> None:
        if not message.whatsapp_consent:
            await self._send({"type": "error", "code": "CONSENT_REQUIRED"})
            return
        try:
            saved = await self.calls.register_contact(
                phone=message.phone,
                whatsapp_consent=True,
                cart_id=self._cart_id,
                order_id=self._order_id,
            )
        except ServiceError:
            log.warning("whatsapp contact rejected", extra={"call_id": self.call_id})
            await self._send({"type": "error", "code": "INVALID_PHONE"})
            return
        phone_hash = str(saved["phone_hash"])
        masked = str(saved["masked_phone"])
        self._phone_hash = phone_hash
        self._masked_phone = masked
        self._on_contact_saved(phone_hash)
        await self._send({"type": "contact_saved", "masked_phone": masked})

    async def _on_playback(self, message: Playback) -> None:
        segment = self._segments.get(message.seq)
        if segment is None or not segment.open:
            return
        self._last_activity = self.now_ms()
        segment.state = message.state
        if message.state == "done":
            segment.played_ms = segment.duration_ms
        elif message.state == "stopped":
            segment.played_ms = min(message.played_ms, segment.duration_ms)
        self._playback.set()
        self._playback = asyncio.Event()
        if segment.kind != "notice":
            self._segment_reported(segment)
        elif message.state == "started":
            return
        elif segment.played_ms >= NOTICE_PLAYED * segment.duration_ms:
            await self._consent()
        else:
            self.end("hangup")  # the notice was stopped: no consent, no call

    async def _consent(self) -> None:
        if self._consented:
            return
        try:
            await self.calls.consent(self.call_id)
            recording = await self._before_consent()
            self._consented = True
            await self.calls.turn(self.call_id, "system", "Recording notice played.")
        except (ServiceError, OSError):
            log.exception("consent could not be stored", extra={"call_id": self.call_id})
            self.end("error")
            return
        self._last_activity = self.now_ms()
        await self._send({"type": "consent", "recording": recording})
        await self._on_consented()

    # ---------- limits ----------

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            now = self.now_ms()
            if now >= self.limits.max_call_s * 1000:
                self.end("max_length")
                return
            if not self._consented:
                if now >= NOTICE_TIMEOUT_S * 1000:
                    self.end("idle")
                    return
                continue
            if not self._busy() and now - self._last_activity >= self.limits.idle_s * 1000:
                self.end("idle")
                return
