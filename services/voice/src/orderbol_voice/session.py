"""One guest call over a WebSocket (pipeline A: VAD -> STT -> agent -> TTS).

Tasks per call: ``_receive`` reads the socket, ``_listen`` runs VAD and
endpointing on the guest's audio, ``_converse`` turns finished utterances into
agent turns, ``_watch`` enforces the call limits. Queues between them are bounded.

Consent (I7): the recording notice is audio segment 0. Until the browser reports
it played to the end, guest audio is dropped, nothing reaches core's transcript
and nothing is recorded.

Barge-in: when the guest starts speaking while a reply is still being produced
or played, the browser is told to stop, the reply's agent stream and TTS are
cancelled, and the agent's memory is cut to what the browser says it played.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from orderbol_voice.audio import FRAME_MS, MAX_CLIENT_FRAME_BYTES, SAMPLE_RATE, ms_of
from orderbol_voice.clients import AgentClient, CallsClient, ServiceError
from orderbol_voice.endpoint import EndpointConfig, Endpointer, SpeechEnded, SpeechStarted
from orderbol_voice.engines import EngineError, Stt, Tts
from orderbol_voice.heard import Segment as HeardSegment
from orderbol_voice.heard import heard_text
from orderbol_voice.protocol import CLIENT_MESSAGE, MAX_TEXT_FRAME, End, Mute, Playback
from orderbol_voice.recording import Recording
from orderbol_voice.vad import WINDOW_BYTES, Vad

log = logging.getLogger("orderbol.voice")

NOTICE = (
    "Namaste! Chulha and Co. mein aapka swagat hai. Yeh call record ki ja rahi hai "
    "taaki aapka order sahi liya ja sake. Recording {days} din mein delete ho jaati hai."
)
GREETING = "Bataiye, aaj aap kya order karna chahenge?"
SORRY = "Maaf kijiye, kuch gadbad ho gayi. Kya aap ek baar phir bol sakte hain?"

FRAME_QUEUE = 64  # about 1.3 s of 20 ms frames; beyond that the oldest are dropped
UTTERANCE_QUEUE = 4
STOP_ACK_S = 1.0  # how long the browser has to report what it played after a stop
NOTICE_PLAYED = 0.9  # share of the notice that must have played to count as heard
NOTICE_TIMEOUT_S = 60.0
SETTLE_TIMEOUT_S = 5.0

AgentState = Literal["notice", "listening", "thinking", "speaking", "ended"]
EndReason = Literal["guest", "hangup", "idle", "max_length", "error", "server"]


@dataclass
class Segment:
    """One audio segment sent to the browser, and how much of it was played."""

    seq: int
    text: str
    duration_ms: float
    reply: Reply | None
    played_ms: float = 0.0
    state: Literal["sent", "started", "done", "stopped"] = "sent"

    @property
    def open(self) -> bool:
        return self.state in ("sent", "started")


@dataclass
class Reply:
    """The assistant's answer to one guest turn (turn 0 is the greeting)."""

    turn: int
    in_agent: bool  # the agent's memory holds it (the greeting is not)
    marks: dict[str, float] = field(default_factory=dict)
    sentences: list[str] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    complete: bool = False  # no more segments will be added
    failed: bool = False  # the agent turn failed: its memory is unknown
    interrupted: bool = False
    settling: bool = False


@dataclass(frozen=True)
class Utterance:
    audio: bytes
    speech_end_ms: float


@dataclass
class SessionDeps:
    stt: Stt
    tts: Tts
    agent: AgentClient
    calls: CallsClient
    vad: Callable[[], Vad]
    recordings: Path
    endpoint: EndpointConfig
    max_call_s: float
    idle_s: float
    retention_days: int


class CallSession:
    def __init__(
        self,
        ws: WebSocket,
        deps: SessionDeps,
        *,
        channel: str,
        table_number: int | None,
    ) -> None:
        self.ws = ws
        self.deps = deps
        self.channel = channel
        self.table_number = table_number
        self.call_id = ""
        self.thread_id = ""
        self._loop = asyncio.get_running_loop()
        self._t0 = self._loop.time()
        self._send_lock = asyncio.Lock()
        self._frames: asyncio.Queue[bytes] = asyncio.Queue(FRAME_QUEUE)
        self._utterances: asyncio.Queue[Utterance] = asyncio.Queue(UTTERANCE_QUEUE)
        self._vad = deps.vad()
        self._endpointer = Endpointer(deps.endpoint)
        self._segments: dict[int, Segment] = {}
        self._seq = 0
        self._turn = 0
        self._reply: Reply | None = None
        self._job: asyncio.Task[None] | None = None
        self._interrupting: asyncio.Task[None] | None = None
        self._background: set[asyncio.Task[Any]] = set()
        self._playback = asyncio.Event()
        self._ended = asyncio.Event()
        self._end_reason: EndReason = "server"
        self._consented = False
        self._muted = False
        self._recording: Recording | None = None
        self._last_activity = 0.0
        self._placed = False
        self._handoff = False
        self._cart_id: str | None = None
        self.stats = {"frames": 0, "dropped_before_consent": 0, "dropped_overflow": 0}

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

    async def _emit_segment(self, reply: Reply | None, kind: str, text: str, pcm: bytes) -> None:
        async with self._send_lock:
            seq = self._seq
            self._seq += 1
            segment = Segment(seq, text, ms_of(len(pcm)), reply)
            self._segments[seq] = segment
            if reply is not None:
                reply.segments.append(segment)
            header = {
                "type": "audio",
                "seq": seq,
                "turn": reply.turn if reply is not None else None,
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
        if self._recording is not None:
            await self._recording.write("assistant", pcm)

    async def _send_segment(self, reply: Reply | None, kind: str, text: str, pcm: bytes) -> None:
        # Shielded: a cancelled reply never leaves a header without its audio.
        await asyncio.shield(self._emit_segment(reply, kind, text, pcm))

    # ---------- the call ----------

    async def run(self) -> EndReason:
        await self.ws.accept()
        try:
            self.call_id = await self.deps.calls.create(
                pipeline="A", channel=self.channel, table_number=self.table_number
            )
        except ServiceError:
            log.exception("could not create the call")
            await self._send({"type": "error", "code": "CALL_FAILED"})
            await self._close(1011)
            return "error"
        self.thread_id = f"call:{self.call_id}"
        await self._send(
            {
                "type": "session",
                "call_id": self.call_id,
                "sample_rate": SAMPLE_RATE,
                "frame_ms": FRAME_MS,
                "max_call_s": self.deps.max_call_s,
            }
        )
        tasks: list[asyncio.Task[Any]] = []
        try:
            notice = NOTICE.format(days=self.deps.retention_days)
            pcm = await self.deps.tts.synthesize(notice)
            await self._state("notice")
            await self._send_segment(None, "notice", notice, pcm)
            tasks = [
                asyncio.create_task(self._receive()),
                asyncio.create_task(self._listen()),
                asyncio.create_task(self._converse()),
                asyncio.create_task(self._watch()),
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
        for task in (self._job, self._interrupting):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        reply = self._reply
        if reply is not None and self._consented and not reply.settling:
            reply.interrupted = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._settle(reply), SETTLE_TIMEOUT_S)
        recording_path = None
        if self._recording is not None:
            await self._recording.close()
            recording_path = self._recording.relative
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
        try:
            await self.deps.calls.end(
                self.call_id, outcome=outcome, cart_id=self._cart_id, recording_path=recording_path
            )
        except ServiceError:
            log.exception("could not end the call", extra={"call_id": self.call_id})
        await self._send({"type": "ended", "reason": reason, "outcome": outcome})
        await self._close(1000)
        log.info(
            "call ended",
            extra={"call_id": self.call_id, "reason": reason, "outcome": outcome, **self.stats},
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

    async def _on_audio(self, data: bytes) -> None:
        if not data or len(data) % 2 or len(data) > MAX_CLIENT_FRAME_BYTES:
            await self._send({"type": "error", "code": "BAD_AUDIO_FRAME"})
            return
        self.stats["frames"] += 1
        if not self._consented or self._muted:
            self.stats["dropped_before_consent"] += not self._consented
            return
        if self._frames.full():
            self._frames.get_nowait()
            self.stats["dropped_overflow"] += 1
        self._frames.put_nowait(data)

    async def _on_control(self, text: str) -> None:
        if len(text) > MAX_TEXT_FRAME:
            await self._send({"type": "error", "code": "BAD_MESSAGE"})
            return
        try:
            message = CLIENT_MESSAGE.validate_json(text)
        except ValidationError:
            await self._send({"type": "error", "code": "BAD_MESSAGE"})
            return
        if isinstance(message, Playback):
            await self._on_playback(message)
        elif isinstance(message, Mute):
            self._muted = message.muted
            self._endpointer.reset()
            self._vad.reset()
        elif isinstance(message, End):
            self.end("guest")

    async def _on_playback(self, message: Playback) -> None:
        segment = self._segments.get(message.seq)
        if segment is None or not segment.open:
            return
        self._last_activity = self.now_ms()
        if message.state == "started":
            segment.state = "started"
            reply = segment.reply
            if reply is not None and reply.segments and reply.segments[0] is segment:
                reply.marks.setdefault("first_audio_played", self.now_ms())
        else:
            segment.state = message.state
            if message.state == "done":
                segment.played_ms = segment.duration_ms
            else:
                segment.played_ms = min(message.played_ms, segment.duration_ms)
        self._playback.set()
        self._playback = asyncio.Event()
        if segment.seq == 0 and segment.reply is None:
            if message.state == "started":
                return
            if segment.played_ms >= NOTICE_PLAYED * segment.duration_ms:
                await self._consent()
            else:
                self.end("hangup")  # the notice was stopped: no consent, no call
            return
        if segment.reply is not None:
            self._maybe_settle(segment.reply)

    async def _consent(self) -> None:
        if self._consented:
            return
        try:
            await self.deps.calls.consent(self.call_id)
            self._recording = await Recording.open(self.deps.recordings, self.call_id)
            self._consented = True
            await self.deps.calls.turn(self.call_id, "system", "Recording notice played.")
        except (ServiceError, OSError):
            log.exception("consent could not be stored", extra={"call_id": self.call_id})
            self.end("error")
            return
        self._last_activity = self.now_ms()
        await self._send({"type": "consent", "recording": True})
        greeting = Reply(turn=0, in_agent=False, sentences=[GREETING])
        self._reply = greeting
        try:
            await self._send_segment(
                greeting, "reply", GREETING, await self.deps.tts.synthesize(GREETING)
            )
            await self._state("speaking")
        except EngineError:
            log.exception("text-to-speech failed for the greeting", extra={"call_id": self.call_id})
        greeting.complete = True
        self._maybe_settle(greeting)

    # ---------- guest speech ----------

    async def _listen(self) -> None:
        buffer = bytearray()
        while True:
            frame = await self._frames.get()
            if self._recording is not None:
                await self._recording.write("guest", frame)
            buffer.extend(frame)
            while len(buffer) >= WINDOW_BYTES:
                window = bytes(buffer[:WINDOW_BYTES])
                del buffer[:WINDOW_BYTES]
                probability = self._vad.probability(window)
                for event in self._endpointer.feed(window, probability):
                    if isinstance(event, SpeechStarted):
                        await self._on_speech_started()
                    elif isinstance(event, SpeechEnded):
                        await self._on_speech_ended(event)

    async def _on_speech_started(self) -> None:
        self._last_activity = self.now_ms()
        await self._send({"type": "speech", "state": "started"})
        reply = self._reply
        if reply is not None and not reply.settling and self._interrupting is None:
            self._interrupting = self._spawn(self._interrupt(reply))

    async def _on_speech_ended(self, event: SpeechEnded) -> None:
        now = self.now_ms()
        self._last_activity = now
        await self._send({"type": "speech", "state": "ended"})
        silence = 0.0 if event.cut else self.deps.endpoint.silence_ms
        utterance = Utterance(event.audio, max(0.0, now - silence))
        if self._utterances.full():
            self._utterances.get_nowait()
            log.warning("utterance dropped: queue full", extra={"call_id": self.call_id})
        self._utterances.put_nowait(utterance)

    # ---------- turns ----------

    async def _converse(self) -> None:
        while True:
            utterance = await self._utterances.get()
            if self._interrupting is not None:
                await asyncio.gather(self._interrupting, return_exceptions=True)
            self._job = asyncio.create_task(self._respond(utterance))
            await asyncio.wait([self._job])
            if not self._job.cancelled():
                exc = self._job.exception()
                if exc is not None:
                    raise exc

    async def _respond(self, utterance: Utterance) -> None:
        self._turn += 1
        turn = self._turn
        marks: dict[str, float] = {"speech_end": utterance.speech_end_ms}
        await self._state("thinking")
        try:
            text = await self.deps.stt.transcribe(utterance.audio)
        except EngineError:
            log.exception("speech-to-text failed", extra={"call_id": self.call_id})
            await self._say(turn, SORRY)
            return
        marks["stt_final"] = self.now_ms()
        if not text:
            await self._state("listening")
            return
        await self._send({"type": "transcript", "role": "guest", "turn": turn, "text": text})
        await self.deps.calls.turn(self.call_id, "guest", text)
        reply = Reply(turn=turn, in_agent=True, marks=marks)
        self._reply = reply
        speak = True
        try:
            async for event in self.deps.agent.stream_turn(
                self.thread_id, text, channel=self.channel, table_number=self.table_number
            ):
                kind = event["type"]
                if kind == "text":
                    marks.setdefault("llm_first_text", self.now_ms())
                    reply.sentences.append(event["text"])
                    if not speak:
                        continue
                    try:
                        pcm = await self.deps.tts.synthesize(event["text"])
                    except EngineError:
                        # What was not spoken was not heard: the reply is cut at settle.
                        log.exception("text-to-speech failed", extra={"call_id": self.call_id})
                        speak = False
                        continue
                    marks.setdefault("tts_first_audio", self.now_ms())
                    await self._send_segment(reply, "reply", event["text"], pcm)
                    await self._state("speaking")
                elif kind == "readback":
                    await self._send(
                        {
                            "type": "readback",
                            "cart_version": event.get("cart_version"),
                            "total_paise": event.get("total_paise"),
                        }
                    )
                elif kind == "placed":
                    self._placed = True
                    await self._send(
                        {
                            "type": "order_placed",
                            "order_number": event.get("order_number"),
                            "total_paise": event.get("total_paise"),
                        }
                    )
                elif kind == "handoff":
                    self._handoff = True
                    await self._send({"type": "handoff", "reason": event.get("reason")})
                elif kind == "done":
                    cart = event.get("cart")
                    if cart:
                        self._cart_id = str(cart["id"])
                    await self._send(
                        {"type": "cart_updated", "cart": cart, "stage": event.get("stage")}
                    )
                elif kind == "error":
                    reply.failed = True
        except ServiceError:
            log.exception("agent turn failed", extra={"call_id": self.call_id})
            reply.failed = True
        if reply.failed and not reply.segments:
            reply.complete = True
            self._reply = None
            await self._say(turn, SORRY)
            return
        reply.complete = True
        self._maybe_settle(reply)

    async def _say(self, turn: int, text: str) -> None:
        """A fixed line outside the agent's memory (errors)."""
        reply = Reply(turn=turn, in_agent=False, sentences=[text])
        self._reply = reply
        try:
            await self._send_segment(reply, "reply", text, await self.deps.tts.synthesize(text))
            await self._state("speaking")
        except EngineError:
            log.exception("text-to-speech failed", extra={"call_id": self.call_id})
        reply.complete = True
        self._maybe_settle(reply)

    # ---------- barge-in and settling ----------

    async def _interrupt(self, reply: Reply) -> None:
        try:
            reply.interrupted = True
            if self._job is not None and not self._job.done() and self._reply is reply:
                self._job.cancel()
                await asyncio.gather(self._job, return_exceptions=True)
            reply.complete = True
            await self._send({"type": "stop_audio", "turn": reply.turn})
            deadline = self._loop.time() + STOP_ACK_S
            while any(s.open for s in reply.segments):
                remaining = deadline - self._loop.time()
                if remaining <= 0:
                    break
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._playback.wait(), remaining)
            await self._settle(reply)
        finally:
            self._interrupting = None

    def _maybe_settle(self, reply: Reply) -> None:
        if reply.complete and not reply.settling and not any(s.open for s in reply.segments):
            self._spawn(self._settle(reply))

    async def _settle(self, reply: Reply) -> None:
        """The reply is over: tell the agent what was heard, store transcript and marks."""
        if reply.settling:
            return
        reply.settling = True
        for segment in reply.segments:
            if segment.open:  # no report from the browser: assume nothing more was played
                segment.state = "stopped"
        heard = heard_text(
            [HeardSegment(s.text, s.duration_ms, s.played_ms) for s in reply.segments]
        )
        full = " ".join(reply.sentences)
        truncated = heard != full
        # Interrupted before any sentence arrived, the agent may still store a whole
        # reply the guest never heard: tell it even when nothing looks truncated.
        if reply.in_agent and not reply.failed and (truncated or reply.interrupted):
            await self._tell_agent(heard)
        if self._consented:
            spoken = heard if truncated else full
            try:
                if spoken:
                    await self.deps.calls.turn(self.call_id, "assistant", spoken)
                if reply.turn > 0 and "speech_end" in reply.marks:
                    await self.deps.calls.marks(
                        self.call_id, reply.turn, reply.marks, truncated=truncated
                    )
            except ServiceError:
                log.exception("could not store the turn", extra={"call_id": self.call_id})
        await self._send(
            {
                "type": "marks",
                "turn": reply.turn,
                "marks": {k: round(v, 1) for k, v in reply.marks.items()},
                "truncated": truncated,
                "heard": heard,
            }
        )
        if self._reply is reply:
            self._reply = None
            if not self._ended.is_set():
                await self._state("listening")

    async def _tell_agent(self, heard: str) -> None:
        for attempt in (1, 2):
            try:
                await self.deps.agent.heard(self.thread_id, heard)
                return
            except ServiceError:
                log.warning("heard failed", extra={"call_id": self.call_id, "attempt": attempt})
        # The agent may now believe the guest heard text they did not (e.g. a
        # read-back): ending the call is safer than going on (I3).
        log.error("agent memory could not be cut; ending the call", extra={"call_id": self.call_id})
        self.end("error")

    # ---------- limits ----------

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            now = self.now_ms()
            if now >= self.deps.max_call_s * 1000:
                self.end("max_length")
                return
            if not self._consented:
                if now >= NOTICE_TIMEOUT_S * 1000:
                    self.end("idle")
                    return
                continue
            busy = (
                self._reply is not None
                or self._endpointer.in_speech
                or (self._job is not None and not self._job.done())
            )
            if not busy and now - self._last_activity >= self.deps.idle_s * 1000:
                self.end("idle")
                return
