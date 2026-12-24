"""Pipeline A: VAD -> speech-to-text -> agent -> text-to-speech, over the call's WebSocket.

Tasks per call besides the shared ones in ``base``: ``_listen`` runs VAD and
endpointing on the guest's audio, ``_converse`` turns finished utterances into agent
turns. Queues between them are bounded.

Barge-in: when the guest starts speaking while a reply is still being produced
or played, the browser is told to stop, the reply's agent stream and TTS are
cancelled, and the agent's memory is cut to what the browser says it played.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass, field
from typing import Any

from orderbol_voice.audio import MAX_CLIENT_FRAME_BYTES, ms_of
from orderbol_voice.base import BaseCall, CallLimits, CallSocket, LineKind, Segment
from orderbol_voice.clients import AgentClient, CallsClient, ServiceError
from orderbol_voice.costs import pipeline_a
from orderbol_voice.endpoint import EndpointConfig, Endpointer, SpeechEnded, SpeechStarted
from orderbol_voice.engines import EngineError, Stt, Tts
from orderbol_voice.heard import Segment as HeardSegment
from orderbol_voice.heard import heard_text
from orderbol_voice.protocol import ClientMessage, Mute
from orderbol_voice.recording import Recording
from orderbol_voice.storage import RecordingStore
from orderbol_voice.vad import WINDOW_BYTES, Vad
from pycommon import tracing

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
SETTLE_TIMEOUT_S = 5.0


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
    recordings: RecordingStore
    endpoint: EndpointConfig
    limits: CallLimits


class CallSession(BaseCall):
    pipeline = "A"
    notice = NOTICE

    def __init__(
        self,
        ws: CallSocket,
        deps: SessionDeps,
        *,
        channel: str,
        table_number: int | None,
        script_id: str | None = None,
        line: LineKind = "browser",
        caller_phone: str | None = None,
    ) -> None:
        super().__init__(
            ws,
            tts=deps.tts,
            calls=deps.calls,
            limits=deps.limits,
            channel=channel,
            table_number=table_number,
            script_id=script_id,
            line=line,
        )
        self.deps = deps
        self._caller_phone = caller_phone
        self._frames: asyncio.Queue[bytes] = asyncio.Queue(FRAME_QUEUE)
        self._utterances: asyncio.Queue[Utterance] = asyncio.Queue(UTTERANCE_QUEUE)
        self._vad = deps.vad()
        self._endpointer = Endpointer(deps.endpoint)
        self._turn = 0
        self._reply: Reply | None = None
        self._job: asyncio.Task[None] | None = None
        self._interrupting: asyncio.Task[None] | None = None
        self._stt_ms = 0.0
        self._llm: dict[str, tuple[int, int]] = {}  # model -> tokens in, out
        self._muted = False
        self._recording: Recording | None = None
        self.stats = {"frames": 0, "dropped_before_consent": 0, "dropped_overflow": 0}

    # ---------- hooks of the shared call ----------

    def _jobs(self) -> Sequence[Coroutine[Any, Any, None]]:
        return (self._listen(), self._converse())

    def _segment_created(self, segment: Segment) -> None:
        if isinstance(segment.owner, Reply):
            segment.owner.segments.append(segment)

    async def _segment_sent(self, segment: Segment, pcm: bytes) -> None:
        if self._recording is not None:
            await self._recording.write("assistant", pcm)

    def _segment_reported(self, segment: Segment) -> None:
        reply = segment.owner
        if not isinstance(reply, Reply):
            return
        if segment.state == "started":
            if reply.segments[0] is segment:
                reply.marks.setdefault("first_audio_played", self.now_ms())
            return
        self._maybe_settle(reply)

    def _busy(self) -> bool:
        return (
            self._reply is not None
            or self._endpointer.in_speech
            or (self._job is not None and not self._job.done())
        )

    async def _cleanup(self) -> None:
        for task in (self._job, self._interrupting):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        reply = self._reply
        if reply is not None and self._consented and not reply.settling:
            reply.interrupted = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._settle(reply), SETTLE_TIMEOUT_S)

    async def _end_fields(self) -> dict[str, Any]:
        cost = pipeline_a(
            stt=self.deps.stt.name,
            stt_ms=self._stt_ms,
            tts=self.deps.tts.name,
            tts_chars=self.tts_chars,
            llm=self._llm,
        )
        fields: dict[str, Any] = {"cost_estimate_paise": cost.paise, "usage": cost.usage()}
        if self._recording is not None:
            await self._recording.close()
            if await self.deps.recordings.save(self.call_id):
                fields["recording_path"] = self._recording.relative
        return fields

    async def _before_consent(self) -> bool:
        self._recording = await Recording.open(self.deps.recordings.root, self.call_id)
        return True

    async def _on_consented(self) -> None:
        await self._say(0, GREETING)

    async def _on_message(self, message: ClientMessage) -> None:
        if isinstance(message, Mute):
            self._muted = message.muted
            self._endpointer.reset()
            self._vad.reset()
        else:
            await self._send({"type": "error", "code": "BAD_MESSAGE"})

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
        marks = {"speech_end": utterance.speech_end_ms}
        with tracing.span("turn", {"turn": self._turn}) as span:
            try:
                await self._answer(self._turn, utterance, marks)
            finally:
                # How long after the guest stopped speaking each step was reached.
                span.set_attributes(
                    {f"{k}_ms": round(v - marks["speech_end"], 1) for k, v in marks.items()}
                )

    async def _answer(self, turn: int, utterance: Utterance, marks: dict[str, float]) -> None:
        await self._state("thinking")
        self._stt_ms += ms_of(len(utterance.audio))
        try:
            with tracing.span(
                "speech-to-text",
                {"engine": self.deps.stt.name, "audio_ms": round(ms_of(len(utterance.audio)), 1)},
            ):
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
                self.thread_id,
                text,
                channel=self.channel,
                table_number=self.table_number,
                phone_hash=self._phone_hash,
                caller_phone=self._caller_phone,
            ):
                kind = event["type"]
                if kind == "text":
                    marks.setdefault("llm_first_text", self.now_ms())
                    reply.sentences.append(event["text"])
                    if not speak:
                        continue
                    try:
                        pcm = await self._synthesize(event["text"])
                    except EngineError:
                        # What was not spoken was not heard: the reply is cut at settle.
                        log.exception("text-to-speech failed", extra={"call_id": self.call_id})
                        speak = False
                        continue
                    marks.setdefault("tts_first_audio", self.now_ms())
                    await self._send_segment(turn, "reply", event["text"], pcm, reply)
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
                elif kind == "llm":
                    n_in, n_out = self._llm.get(event["model"], (0, 0))
                    self._llm[event["model"]] = (
                        n_in + event["input_tokens"],
                        n_out + event["output_tokens"],
                    )
                elif kind == "handoff":
                    self._handoff = True
                    await self._send({"type": "handoff", "reason": event.get("reason")})
                elif kind == "contact_saved":
                    await self._send(
                        {"type": "contact_saved", "masked_phone": event.get("masked_phone")}
                    )
                elif kind == "done":
                    cart = event.get("cart")
                    if cart:
                        self._cart_id, self._order_id = str(cart["id"]), None
                    elif event.get("order"):
                        self._order_id = str(event["order"]["id"])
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
        """A fixed line outside the agent's memory (the greeting, errors)."""
        reply = Reply(turn=turn, in_agent=False, sentences=[text])
        self._reply = reply
        try:
            pcm = await self._synthesize(text)
            await self._send_segment(turn, "reply", text, pcm, reply)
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
