"""Pipeline B: a realtime speech-to-speech model over WebRTC, run by the server.

The guest's audio goes straight from the browser to the model. This service controls the
call over two connections of its own: the call's WebSocket to the browser (notice,
consent, read-back audio, captions) and a sideband WebSocket to the model's session
(events, tools). The browser holds no credential of any kind.

What the browser or the model cannot do (I3, I4, I9):

- Only function calls in the model's responses, seen on the sideband, run; they run here,
  against the MCP server. The model has no tool that confirms or places an order.
- ``confirm_order`` makes core's read-back. This service speaks it word for word in its
  own voice, because the model's speech cannot be checked against the cart. The model is
  kept from answering until the guest's reply has been judged.
- The order is placed by code, and only if a guest turn that started after the read-back
  had played to its end reads as a yes by rule, and the cart has not changed. The
  confirmation token never leaves this service.
- If the session's instructions or tools are changed by anyone else, or the sideband is
  lost, the call is hung up: the model never talks to a guest unsupervised.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket
from opentelemetry import trace
from opentelemetry.trace import SpanKind

from orderbol_ordering.cart import (
    RETRY_PLACE,
    CartSession,
    cart_view,
    place_arguments,
    request_readback,
)
from orderbol_ordering.rules import gate_by_rules, mentions_allergy, unsafe_allergen_claim
from orderbol_ordering.tools import McpConnector, ToolResult, Tools, ToolSpec, unavailable
from orderbol_voice.base import BaseCall, CallLimits, Segment
from orderbol_voice.clients import CallsClient, ServiceError
from orderbol_voice.costs import RealtimeUsage, pipeline_b
from orderbol_voice.engines import EngineError, Tts
from orderbol_voice.heard import Segment as HeardSegment
from orderbol_voice.heard import heard_text
from orderbol_voice.protocol import MAX_OFFER_FRAME, ClientMessage, Connected, Offer
from orderbol_voice.realtime_client import CreatedCall, RealtimeClient, RealtimeError, Sideband
from orderbol_voice.realtime_prompt import (
    CALL_STAFF,
    CONFIRM_ORDER,
    MENU_AND_CART_TOOLS,
    READBACK_LANGUAGES,
    STAFF_REASONS,
    RealtimeConfig,
    instructions,
    model_tools,
    session_config,
    turn_detection,
)
from pycommon import tracing

log = logging.getLogger("orderbol.voice")

NOTICE = (
    "Namaste! Chulha and Co. mein aapka swagat hai. Yeh call record ki ja rahi hai: "
    "aapki baat likh kar save hoti hai taaki aapka order sahi liya ja sake, aur {days} "
    "din mein delete ho jaati hai."
)
SORRY = "Maaf kijiye, kuch gadbad ho gayi. Kya aap ek baar phir bol sakte hain?"
ALLERGY_LINE = (
    "Maaf kijiye, allergy ke baare mein main pakka nahi bata sakta. "
    "Hamara staff abhi aapki madad karega."
)
NOT_READ = (
    "The guest spoke before the order was read back, so it was not read and nothing is "
    "placed. Answer what they said; call confirm_order again when they are done."
)

CONNECT_TIMEOUT_S = 20.0  # from the offer to media flowing and the sideband attached
QUIET_TIMEOUT_S = 10.0  # how long a read-back waits for the model to finish speaking
TRANSCRIPT_WAIT_S = 4.0  # how long the gate waits for the transcript of the guest's reply
CREATE_WAIT_S = 5.0
DRAIN_TIMEOUT_S = 5.0
MAX_JOBS = 16
MAX_FAILURES = 3
MAX_LOG = 512

Job = Callable[[], Awaitable[None]]
LogEntry = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class RealtimeDeps:
    client: RealtimeClient
    tts: Tts
    calls: CallsClient
    mcp: McpConnector
    config: RealtimeConfig
    dishes: tuple[str, ...]
    limits: CallLimits


@dataclass
class Readback:
    """Core's read-back of one cart version, and the segment it was spoken in."""

    cart_id: str
    version: int
    token: str = field(repr=False)
    text: str
    total_paise: int
    language: str
    segment: Segment | None = None
    agreed: bool = False  # a yes that the guest went on speaking after

    @property
    def heard(self) -> bool:
        return self.segment is not None and self.segment.state == "done"


@dataclass
class GuestTurn:
    """One stretch of guest speech, known by the conversation item it became."""

    turn: int
    item_id: str
    answers: Readback | None  # the read-back that had played to its end before it began
    audio_start_ms: float
    marks: dict[str, float] = field(default_factory=dict)
    text: str | None = None
    transcribed: asyncio.Event = field(default_factory=asyncio.Event)
    truncated: bool = False
    closed: bool = False


class _NoTools:
    """Stands in when the MCP server cannot be reached: every call says so."""

    async def call(self, name: str, args: Mapping[str, Any]) -> ToolResult:
        return unavailable()

    async def read(self, uri: str) -> str:
        return ""

    async def specs(self) -> dict[str, ToolSpec]:
        return {}


class RealtimeCall(BaseCall):
    pipeline = "B"
    notice = NOTICE
    max_text_frame = MAX_OFFER_FRAME

    def __init__(
        self,
        ws: WebSocket,
        deps: RealtimeDeps,
        *,
        channel: str,
        table_number: int | None,
        script_id: str | None = None,
    ) -> None:
        super().__init__(
            ws,
            tts=deps.tts,
            calls=deps.calls,
            limits=deps.limits,
            channel=channel,
            table_number=table_number,
            script_id=script_id,
        )
        self.deps = deps
        self.usage = RealtimeUsage()
        self._instructions = instructions(deps.dishes, table_number)
        self._tools: list[dict[str, Any]] = []
        self._offer: asyncio.Future[str] = self._loop.create_future()
        self._connected = asyncio.Event()
        self._attached = asyncio.Event()
        self._creating: asyncio.Task[CreatedCall] | None = None
        self._side: Sideband | None = None
        # the guest's side; a turn is one stretch of speech, numbered from 1
        self._cart = CartSession(channel=channel, table_number=table_number)
        self._readback: Readback | None = None
        self._turns: dict[str, GuestTurn] = {}
        self._turn = 0
        self._guest_speaking = False
        # the model's side
        self._holding = False  # the model may not answer by itself
        self._response: str | None = None  # id of the response in progress
        self._response_started_ns = time.time_ns()
        self._response_turns: dict[str, GuestTurn | None] = {}
        self._expecting = False  # a response is due and has not started
        self._ask_again = False  # ask for another response when this one is over
        self._model_speaking = False
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._said: dict[str, str] = {}
        self._cut: set[str] = set()  # responses stopped for an unsafe allergy claim
        self._ran: set[str] = set()  # function calls already run
        self._failures = 0
        self._staff_asked: set[str] = set()
        # tool work and the stored transcript: each one at a time, in order
        self._queue: asyncio.Queue[Job] = asyncio.Queue(MAX_JOBS)
        self._working = False
        self._log: deque[LogEntry] = deque()
        self._log_added = asyncio.Event()
        self.stats = {"tool_calls": 0, "refused_calls": 0, "readbacks": 0}

    # ---------- hooks of the shared call ----------

    def _jobs(self) -> Sequence[Coroutine[Any, Any, None]]:
        return (self._converse(), self._work(), self._scribe())

    async def _on_audio(self, data: bytes) -> None:
        # Guest audio travels over WebRTC; this socket takes none.
        await self._send({"type": "error", "code": "BAD_AUDIO_FRAME"})

    async def _on_message(self, message: ClientMessage) -> None:
        if isinstance(message, Offer):
            if not self._consented:
                await self._send({"type": "error", "code": "CONSENT_REQUIRED"})
            elif self._offer.done():
                await self._send({"type": "error", "code": "ALREADY_CONNECTED"})
            else:
                self._offer.set_result(message.sdp)
        elif isinstance(message, Connected):
            self._connected.set()
        # ``mute`` needs nothing here: the browser silences its own track.

    async def _on_consented(self) -> None:
        """Nothing to do: the browser now opens the microphone and sends its offer."""

    def _on_contact_saved(self, phone_hash: str) -> None:
        self._cart.phone_hash = phone_hash

    def _busy(self) -> bool:
        return (
            self._working
            or not self._queue.empty()
            or self._guest_speaking
            or self._model_speaking
            or self._response is not None
            or self._segment_open()
        )

    def _segment_open(self) -> bool:
        return any(s.open for s in self._segments.values())

    def _segment_reported(self, segment: Segment) -> None:
        turn = self._current()
        if segment.state == "started":
            if turn is not None and segment.turn == turn.turn:
                turn.marks.setdefault("first_audio_played", self.now_ms())
            return
        heard = heard_text([HeardSegment(segment.text, segment.duration_ms, segment.played_ms)])
        if heard:
            self._log_assistant(heard)
        self._spawn(self._after_speech())

    async def _cleanup(self) -> None:
        self._side = None
        await self._hang_up()
        turn = self._current()
        if turn is not None:
            self._close_turn(turn)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(DRAIN_TIMEOUT_S):
                while self._log:
                    await self._write_next(wait_s=0.5)

    async def _end_fields(self) -> dict[str, Any]:
        cost = pipeline_b(
            model=self.deps.config.model,
            transcribe_model=self.deps.config.transcribe_model,
            usage=self.usage,
            tts=self.deps.tts.name,
            tts_chars=self.tts_chars,
        )
        return {"cost_estimate_paise": cost.paise, "usage": cost.usage()}

    async def _hang_up(self) -> None:
        if self._creating is None:
            return
        try:
            created = await asyncio.wait_for(self._creating, CREATE_WAIT_S)
            await self.deps.client.hangup(created.call_id)
        except (RealtimeError, TimeoutError):
            log.warning("could not hang up the realtime call", extra={"call_id": self.call_id})

    # ---------- connecting ----------

    async def _converse(self) -> None:
        """Connect the browser to the model, attach, then follow the session's events."""
        offer = await self._offer
        async with self._mcp() as tools:
            specs = await tools.specs()
        self._tools = model_tools(specs)
        if not specs:
            await self._fail()
            return
        config = session_config(
            self.deps.config,
            instructions=self._instructions,
            tools=self._tools,
            dishes=self.deps.dishes,
        )
        # Kept as a task: if the guest leaves meanwhile, the call is still hung up.
        self._creating = asyncio.create_task(self.deps.client.create_call(offer, config))
        try:
            created = await asyncio.shield(self._creating)
            await self._send({"type": "answer", "sdp": created.answer_sdp})
            async with self.deps.client.attach(created.call_id) as side:
                self._side = side
                # Everything again, not only turn detection: whatever the browser may
                # have changed before this service was attached is overwritten.
                await self._event(
                    "session.update",
                    session={
                        "type": "realtime",
                        "instructions": self._instructions,
                        "tools": self._tools,
                        "tool_choice": "auto",
                        "audio": {
                            "input": {
                                "turn_detection": turn_detection(self.deps.config, respond=True)
                            }
                        },
                    },
                )
                self._attached.set()
                async for event in side:
                    await self._on_event(event)
        except RealtimeError:
            log.exception("realtime session failed", extra={"call_id": self.call_id})
        await self._fail()

    async def _fail(self) -> None:
        if not self._ended.is_set():
            await self._send({"type": "error", "code": "CALL_FAILED"})
            self.end("error")

    async def _event(self, kind: str, **fields: Any) -> None:
        if self._side is None:
            raise RealtimeError("realtime sideband: not attached")
        await self._side.send({"type": kind, **fields})

    # ---------- the session's events ----------

    async def _on_event(self, event: dict[str, Any]) -> None:
        kind = event["type"]
        if kind == "session.updated":
            self._check_session(event.get("session") or {})
        elif kind == "input_audio_buffer.speech_started":
            await self._on_speech_started(event)
        elif kind == "input_audio_buffer.speech_stopped":
            await self._on_speech_stopped(event)
        elif kind == "conversation.item.input_audio_transcription.completed":
            await self._on_transcript(event["item_id"], str(event.get("transcript") or ""))
        elif kind == "conversation.item.input_audio_transcription.failed":
            turn = self._turns.get(event["item_id"])
            if turn is not None:
                turn.transcribed.set()
        elif kind == "response.created":
            self._response = event["response"]["id"]
            self._response_started_ns = time.time_ns()
            self._response_turns[event["response"]["id"]] = self._current()
            self._expecting = False
            self._quiet.clear()
        elif kind == "response.output_audio_transcript.delta":
            await self._on_said(event["response_id"], str(event.get("delta") or ""))
        elif kind == "response.output_audio_transcript.done":
            await self._on_caption(event["response_id"], str(event.get("transcript") or ""))
        elif kind == "output_audio_buffer.started":
            await self._on_model_audio(event["response_id"])
        elif kind in ("output_audio_buffer.stopped", "output_audio_buffer.cleared"):
            await self._on_model_audio_over(event["response_id"], cut=kind.endswith("cleared"))
        elif kind == "response.done":
            await self._on_response_done(event["response"])
        elif kind == "error":
            await self._on_error(event.get("error") or {})

    def _check_session(self, session: dict[str, Any]) -> None:
        """The browser shares the session and may try to change it: hang up if it did."""
        tools = session.get("tools")
        names = [t.get("name") for t in tools] if isinstance(tools, list) else None
        text = session.get("instructions")
        if (names is not None and names != [t["name"] for t in self._tools]) or (
            isinstance(text, str) and text.split() != self._instructions.split()
        ):
            log.error("realtime session was changed from outside", extra={"call_id": self.call_id})
            self.end("error")

    async def _on_speech_started(self, event: dict[str, Any]) -> None:
        self._last_activity = self.now_ms()
        self._guest_speaking = True
        previous = self._current()
        if previous is not None:
            previous.truncated = previous.truncated or self._model_speaking or self._segment_open()
            self._close_turn(previous)
        self._turn += 1
        readback = self._readback
        turn = GuestTurn(
            self._turn,
            event["item_id"],
            answers=readback if readback is not None and readback.heard else None,
            audio_start_ms=float(event.get("audio_start_ms") or 0),
        )
        self._turns[turn.item_id] = turn
        await self._send({"type": "speech", "state": "started"})
        for segment in list(self._segments.values()):
            if segment.open and segment.turn is not None:
                # What is not reported as played to its end was not heard.
                await self._send({"type": "stop_audio", "turn": segment.turn})

    async def _on_speech_stopped(self, event: dict[str, Any]) -> None:
        now = self.now_ms()
        self._last_activity = now
        self._guest_speaking = False
        await self._send({"type": "speech", "state": "ended"})
        turn = self._turns.get(event["item_id"])
        if turn is None:
            return
        end = float(event.get("audio_end_ms") or 0)
        self.usage.guest_audio_ms += max(0.0, end - turn.audio_start_ms)
        turn.marks["speech_end"] = max(0.0, now - self.deps.config.silence_ms)
        self._log_entry(lambda wait_s: self._store_guest(turn, wait_s))
        await self._state("thinking")
        if self._holding:
            self._do(lambda: self._answer(turn))
        else:
            self._expecting = True

    async def _on_transcript(self, item_id: str, text: str) -> None:
        turn = self._turns.get(item_id)
        if turn is None or turn.transcribed.is_set():
            return  # not guest speech this service heard begin
        turn.text = text.strip()
        turn.marks.setdefault("stt_final", self.now_ms())
        turn.transcribed.set()
        if not turn.text:
            return
        await self._send(
            {"type": "transcript", "role": "guest", "turn": turn.turn, "text": turn.text}
        )
        if mentions_allergy(turn.text):
            self._do(self._allergy_mentioned)

    async def _on_said(self, response_id: str, delta: str) -> None:
        said = self._said.get(response_id, "") + delta
        self._said[response_id] = said
        turn = self._response_turns.get(response_id)
        if turn is not None:
            turn.marks.setdefault("llm_first_text", self.now_ms())
        if response_id not in self._cut and unsafe_allergen_claim(said):
            # Stop it mid-sentence and say what is true instead (I5).
            self._cut.add(response_id)
            log.warning("unsafe allergy claim stopped", extra={"call_id": self.call_id})
            await self._event("response.cancel", response_id=response_id)
            await self._event("output_audio_buffer.clear")
            self._do(self._correct_allergy_claim)

    async def _on_caption(self, response_id: str, text: str) -> None:
        if not text:
            return
        self._said[response_id] = text
        turn = self._response_turns.get(response_id)
        await self._send(
            {
                "type": "caption",
                "id": response_id,
                "turn": turn.turn if turn is not None else 0,
                "text": text,
            }
        )

    async def _on_model_audio(self, response_id: str) -> None:
        self._model_speaking = True
        self._quiet.clear()
        turn = self._response_turns.get(response_id)
        if turn is not None:
            turn.marks.setdefault("tts_first_audio", self.now_ms())
        await self._state("speaking")

    async def _on_model_audio_over(self, response_id: str, *, cut: bool) -> None:
        self._last_activity = self.now_ms()
        self._model_speaking = False
        text = self._said.pop(response_id, "")
        if text:
            # The API says where it cut its own history, not how long the whole reply
            # was, so the words the guest missed cannot be removed here.
            self._log_assistant(f"{text} [cut off]" if cut else text)
        turn = self._response_turns.get(response_id)
        if turn is not None and cut:
            turn.truncated = True
        await self._after_speech()

    async def _on_response_done(self, response: dict[str, Any]) -> None:
        self._last_activity = self.now_ms()
        self._response = None
        self.usage.add(response.get("usage"))
        self._trace_response(response)
        fresh = [
            item
            for item in response.get("output") or []
            if item.get("type") == "function_call"
            and item.get("status") == "completed"
            and item["call_id"] not in self._ran
        ]
        self._ran.update(item["call_id"] for item in fresh)
        if fresh:
            self._ask_again = False
            answered = self._response_turns.get(response.get("id") or "")
            after = answered.turn if answered is not None else 0
            self._do(lambda: self._run_calls(fresh, after))
        elif response.get("status") == "failed":
            self._ask_again = False
            self._failures += 1
            log.error(
                "realtime response failed",
                extra={"call_id": self.call_id, "failures": self._failures},
            )
            if self._failures >= MAX_FAILURES:
                await self._fail()
                return
            self._do(lambda: self._say(SORRY))
        elif self._ask_again:
            self._ask_again = False
            await self._ask_model()
        await self._after_speech()

    def _trace_response(self, response: dict[str, Any]) -> None:
        """One span per answer of the model: when it started, and its tokens."""
        usage = RealtimeUsage()
        usage.add(response.get("usage"))
        model = self.deps.config.model
        span = trace.get_tracer("orderbol").start_span(
            f"realtime {model}",
            kind=SpanKind.CLIENT,
            start_time=self._response_started_ns,
            attributes={
                "langfuse.observation.type": "generation",
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": "openai",
                "gen_ai.request.model": model,
                "gen_ai.usage.input_tokens": usage.text_in + usage.audio_in,
                "gen_ai.usage.output_tokens": usage.text_out + usage.audio_out,
                "orderbol.audio_input_tokens": usage.audio_in,
                "orderbol.audio_output_tokens": usage.audio_out,
                "turn": self._turn,
            },
        )
        if response.get("status") == "failed":
            tracing.fail(span, "response_failed")
        span.end()

    async def _on_error(self, error: dict[str, Any]) -> None:
        code = str(error.get("code") or "")
        log.warning("realtime error event", extra={"call_id": self.call_id, "code": code})
        if code == "conversation_already_has_active_response":
            self._expecting = False
            self._ask_again = True

    # ---------- state ----------

    def _current(self) -> GuestTurn | None:
        return next(reversed(self._turns.values()), None)

    async def _after_speech(self) -> None:
        """Something stopped speaking or working: settle the turn if all is quiet."""
        if self._model_speaking or self._response is not None:
            return
        self._quiet.set()
        if self._segment_open() or self._working or not self._queue.empty():
            return
        turn = self._current()
        if turn is not None and "tts_first_audio" in turn.marks:
            self._close_turn(turn)
        if not (self._guest_speaking or self._expecting or self._ended.is_set()):
            await self._state("listening")

    def _close_turn(self, turn: GuestTurn) -> None:
        """The reply to this turn is over (or never came): its marks are final."""
        if turn.closed or "speech_end" not in turn.marks:
            return
        turn.closed = True
        self._log_entry(lambda _: self._store_marks(turn))

    # ---------- telling the model ----------

    async def _allow_model(self, allowed: bool) -> None:
        self._holding = not allowed
        await self._event(
            "session.update",
            session={
                "type": "realtime",
                "audio": {
                    "input": {"turn_detection": turn_detection(self.deps.config, respond=allowed)}
                },
            },
        )

    async def _note(self, text: str) -> None:
        """Context from the restaurant system, as a system message."""
        await self._event(
            "conversation.item.create",
            item={
                "type": "message",
                "role": "system",
                "content": [{"type": "input_text", "text": text}],
            },
        )

    async def _ask_model(self) -> None:
        """Ask for a response, unless one is due anyway."""
        if self._guest_speaking and not self._holding:
            return  # the model answers when the guest stops
        if self._response is not None or self._expecting:
            self._ask_again = True
            return
        self._expecting = True
        await self._event("response.create")

    async def _resume(self, note: str) -> None:
        """Give the conversation back to the model after a read-back."""
        self._readback = None
        await self._allow_model(True)
        await self._note(note)
        await self._ask_model()

    # ---------- work, one job at a time ----------

    def _do(self, job: Job) -> None:
        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull:
            log.error("too much work queued; ending the call", extra={"call_id": self.call_id})
            self.end("error")

    async def _work(self) -> None:
        await asyncio.shield(self._offer)
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_S):
                await self._attached.wait()
                await self._connected.wait()
        except TimeoutError:
            log.warning("realtime call did not connect", extra={"call_id": self.call_id})
            await self._fail()
            return
        try:
            await self._note(
                "The guest has heard the recording notice and is connected. Greet them in "
                "one short sentence and ask what they would like to order."
            )
            await self._ask_model()
            while True:
                job = await self._queue.get()
                self._working = True
                try:
                    with tracing.span("realtime job", {"turn": self._turn}):
                        await job()
                finally:
                    self._working = False
                await self._after_speech()
        except RealtimeError:
            log.exception("realtime session lost", extra={"call_id": self.call_id})
            await self._fail()

    @contextlib.asynccontextmanager
    async def _mcp(self) -> AsyncIterator[Tools]:
        """An MCP session for one job; tools that answer "unavailable" if there is none."""
        session = self.deps.mcp.session()
        try:
            tools: Tools = await session.__aenter__()
        except Exception:
            log.exception("the MCP server cannot be reached", extra={"call_id": self.call_id})
            yield _NoTools()
            return
        try:
            yield tools
        except BaseException:
            if not await session.__aexit__(*sys.exc_info()):
                raise
        else:
            await session.__aexit__(None, None, None)

    async def _run_calls(self, calls: list[dict[str, Any]], after_turn: int) -> None:
        """Run the function calls of one response to guest turn ``after_turn``.
        ``confirm_order`` goes last: it reads back the cart as the others left it."""
        before = self._cart.version
        readback: Readback | None = None
        async with self._mcp() as tools:
            for item in sorted(calls, key=lambda c: c.get("name") == CONFIRM_ORDER):
                self.stats["tool_calls"] += 1
                args = _arguments(item)
                name = item.get("name")
                if args is None:
                    result = ToolResult(
                        False, {"code": "BAD_ARGUMENTS", "message": "Arguments must be an object."}
                    )
                elif name in MENU_AND_CART_TOOLS:
                    result = await self._cart.run(str(name), args, call=tools.call)
                elif name == CALL_STAFF:
                    reason = args.get("reason")
                    result = await self._staff(
                        tools, str(reason) if reason in STAFF_REASONS else "other"
                    )
                elif name == CONFIRM_ORDER:
                    asked = args.get("language")
                    language = asked if asked in READBACK_LANGUAGES else "hinglish"
                    result, readback = await self._prepare_readback(tools, language)
                else:
                    self.stats["refused_calls"] += 1
                    log.warning("refused a function call", extra={"call_id": self.call_id})
                    result = ToolResult(
                        False, {"code": "UNKNOWN_TOOL", "message": "There is no such tool."}
                    )
                await self._event(
                    "conversation.item.create",
                    item={
                        "type": "function_call_output",
                        "call_id": item["call_id"],
                        "output": result.text(),
                    },
                )
        if self._cart.version != before:
            await self._show_cart()
        if readback is not None:
            await self._read_back(readback, after_turn)
        else:
            await self._ask_model()

    async def _show_cart(self) -> None:
        if self._cart.cart_id:
            self._cart_id, self._order_id = self._cart.cart_id, None
        await self._send(
            {
                "type": "cart_updated",
                "cart": cart_view(self._cart.cart),
                "stage": "placed" if self._placed and self._cart.cart is None else "ordering",
            }
        )

    async def _staff(self, tools: Tools, reason: str) -> ToolResult:
        """Ask for a person, once per reason and call."""
        if reason in self._staff_asked:
            return ToolResult(True, {"status": "Staff have already been asked."})
        body: dict[str, Any] = {"reason": reason, "channel": self.channel}
        if self.table_number:
            body["table_number"] = self.table_number
        if self._cart.cart_id:
            body["cart_id"] = self._cart.cart_id
        result = await tools.call("request_staff", body)
        if result.ok:
            self._staff_asked.add(reason)
            self._handoff = True
            await self._send({"type": "handoff", "reason": reason})
        return result

    async def _speak(self, kind: str, text: str, pcm: bytes) -> Segment:
        """Audio in this service's own voice, as part of the reply to the current turn."""
        turn = self._current()
        if turn is not None:
            turn.marks.setdefault("tts_first_audio", self.now_ms())
        segment = await self._send_segment(self._turn, kind, text, pcm)
        await self._state("speaking")
        return segment

    async def _say(self, text: str) -> None:
        """A fixed line."""
        try:
            pcm = await self._synthesize(text)
        except EngineError:
            log.exception("text-to-speech failed", extra={"call_id": self.call_id})
            return
        await self._speak("reply", text, pcm)

    # ---------- allergies (I5) ----------

    async def _allergy_mentioned(self) -> None:
        async with self._mcp() as tools:
            asked = await self._staff(tools, "allergy")
        if asked.ok:
            await self._note(
                "The guest mentioned an allergy. A staff member has been asked to come and "
                "confirm. Never say a dish is safe; say only what the menu lists."
            )

    async def _correct_allergy_claim(self) -> None:
        async with self._mcp() as tools:
            await self._staff(tools, "allergy")
        await self._note(
            "Your last reply was stopped: it said or implied a dish is safe for an allergy, "
            "which is never allowed. The guest was told a staff member will help."
        )
        await self._say(ALLERGY_LINE)

    # ---------- the read-back gate (I3, I4) ----------

    async def _prepare_readback(
        self, tools: Tools, language: str
    ) -> tuple[ToolResult, Readback | None]:
        """Core's read-back. The model is told only that it is happening."""
        if self._cart.cart_id is None:
            return ToolResult(False, {"code": "EMPTY_CART", "message": "The cart is empty."}), None
        asked = await request_readback(self._cart.cart_id, self._cart.version, call=tools.call)
        if asked.fresh_cart is not None:
            self._cart.update(asked.fresh_cart)
        if not asked.result.ok:
            return asked.result, None
        data = asked.result.data
        self._cart.update(data["cart"])
        readback = Readback(
            cart_id=data["cart"]["id"],
            version=data["cart"]["version"],
            token=data["confirmation_token"],
            text=data[f"text_{language}"],
            total_paise=data["cart"]["totals"]["total_paise"],
            language=language,
        )
        status = "The restaurant system is now reading the order back. Say nothing."
        return ToolResult(True, {"status": status}), readback

    async def _read_back(self, readback: Readback, after_turn: int) -> None:
        """Speak the read-back once the model is quiet, then wait for the guest's answer.
        Not if the guest has said anything since turn ``after_turn``: they may want a
        change."""
        self._readback = None
        if self._turn != after_turn and not self._holding:
            await self._note(NOT_READ)  # the model answers that turn by itself
            return
        self.stats["readbacks"] += 1
        await self._allow_model(False)
        try:
            pcm = await self._synthesize(readback.text)
        except EngineError:
            log.exception("the read-back could not be spoken", extra={"call_id": self.call_id})
            await self._stuck("The order could not be read back, so nothing was placed.")
            return
        try:
            await asyncio.wait_for(self._quiet.wait(), QUIET_TIMEOUT_S)
        except TimeoutError:
            await self._event("response.cancel")
            await self._event("output_audio_buffer.clear")
        if self._turn != after_turn:
            await self._resume(NOT_READ)
            return
        await self._send(
            {
                "type": "readback",
                "cart_version": readback.version,
                "total_paise": readback.total_paise,
            }
        )
        self._readback = readback
        readback.segment = await self._speak("readback", readback.text, pcm)

    async def _answer(self, turn: GuestTurn) -> None:
        """Judge what the guest said after (or over) a read-back. Rules only: a reply
        the rules cannot read is not a yes."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(turn.transcribed.wait(), TRANSCRIPT_WAIT_S)
        readback = self._readback
        if readback is None:
            return  # already settled; the model has been asked to go on
        if turn.text == "":  # a cough or noise
            if readback.agreed and self._turn == turn.turn:
                await self._place(readback)
            return
        verdict = gate_by_rules(turn.text) if turn.text else None
        if verdict != "yes":
            await self._resume(
                "The guest did not say a clear yes to the read-back, so nothing is placed. "
                "Respond to what they said: make the change they asked for, or ask what "
                "they would like. When they want to place the order, call confirm_order "
                "again."
            )
        elif turn.answers is not readback or readback.version != self._cart.version:
            # Not heard to the end, or not this cart any more: read it again.
            await self._read_back_again(readback.language, turn.turn)
        elif self._turn != turn.turn:
            readback.agreed = True  # they went on speaking: their last word counts
        else:
            await self._place(readback)

    async def _read_back_again(self, language: str, after_turn: int) -> None:
        self._readback = None
        async with self._mcp() as tools:
            result, readback = await self._prepare_readback(tools, language)
        if readback is None:
            await self._resume(
                f"The order could not be read back ({result.code}), so nothing is placed. "
                "Check the cart with view_cart and tell the guest."
            )
            return
        await self._show_cart()
        await self._read_back(readback, after_turn)

    async def _place(self, readback: Readback) -> None:
        """Place the order the guest just confirmed. Only ``_answer`` calls this."""
        self._readback = None  # one read-back, one answer
        turn = self._turn
        args = place_arguments(self.thread_id, readback.cart_id, readback.version, readback.token)
        async with self._mcp() as tools:
            result = await tools.call("place_order", args)
            if result.code == "TOOL_UNAVAILABLE":
                # It may have gone through: the same key returns the same order (I4).
                result = await tools.call("place_order", args)
        if result.ok:
            order = result.data
            total = order["totals"]["total_paise"]
            self._placed = True
            self._cart_id, self._order_id = readback.cart_id, str(order["id"])
            self._cart.close()
            await self._send(
                {"type": "order_placed", "order_number": order["number"], "total_paise": total}
            )
            await self._show_cart()
            await self._resume(
                f"The order is placed. Order number {order['number']}, total "
                f"{total // 100}.{total % 100:02d} rupees. Tell the guest and thank them."
            )
        elif result.code in RETRY_PLACE:
            if isinstance(result.data.get("cart"), dict):
                self._cart.update(result.data["cart"])
            await self._read_back_again(readback.language, turn)
        else:
            await self._stuck("The order could not be placed.")

    async def _stuck(self, what: str) -> None:
        async with self._mcp() as tools:
            staff = await self._staff(tools, "agent_stuck")
        helped = "A staff member has been asked to help." if staff.ok else "Staff were not reached."
        await self._resume(
            f"{what} {helped} Tell the guest that, and never say the order is placed."
        )

    # ---------- the stored transcript and marks, in order ----------

    def _log_entry(self, entry: LogEntry) -> None:
        if len(self._log) >= MAX_LOG:
            log.error("transcript backlog is full", extra={"call_id": self.call_id})
            return
        self._log.append(entry)
        self._log_added.set()

    def _log_assistant(self, text: str) -> None:
        async def store(_: float) -> None:
            await self.calls.turn(self.call_id, "assistant", text)

        self._log_entry(store)

    async def _store_guest(self, turn: GuestTurn, wait_s: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(turn.transcribed.wait(), wait_s)
        if turn.text:
            await self.calls.turn(self.call_id, "guest", turn.text)

    async def _store_marks(self, turn: GuestTurn) -> None:
        marks = {k: round(v, 1) for k, v in turn.marks.items()}
        await self.calls.marks(self.call_id, turn.turn, marks, truncated=turn.truncated)
        await self._send(
            {
                "type": "marks",
                "turn": turn.turn,
                "marks": marks,
                "truncated": turn.truncated,
                "heard": "",
            }
        )

    async def _scribe(self) -> None:
        while True:
            while self._log:
                await self._write_next(wait_s=TRANSCRIPT_WAIT_S)
            self._log_added.clear()
            await self._log_added.wait()

    async def _write_next(self, *, wait_s: float) -> None:
        """Store the oldest entry. Once begun it is finished even if the call ends."""
        write = asyncio.ensure_future(self._log.popleft()(wait_s))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            with contextlib.suppress(ServiceError):
                await write
            raise
        except ServiceError:
            log.exception("could not store the turn", extra={"call_id": self.call_id})


def _arguments(item: dict[str, Any]) -> dict[str, Any] | None:
    try:
        args = json.loads(item.get("arguments") or "{}")
    except json.JSONDecodeError:
        return None
    return args if isinstance(args, dict) else None
