"""In-memory engines and service clients for tests, the load test and local UI work
without API keys. Each behaves like its real counterpart at the interface."""

from __future__ import annotations

import asyncio
import uuid
from collections import deque
from collections.abc import AsyncIterator, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from orderbol_voice.audio import tone
from orderbol_voice.clients import ServiceError
from orderbol_voice.engines import EngineError


class FakeStt:
    name = "fake-stt"

    def __init__(self, transcripts: Iterable[str] = (), *, delay_s: float = 0.0) -> None:
        self.transcripts = deque(transcripts)
        self.delay_s = delay_s
        self.audio_ms: list[float] = []

    async def transcribe(self, pcm: bytes) -> str:
        self.audio_ms.append(len(pcm) / 32)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        return self.transcripts.popleft() if self.transcripts else ""

    async def aclose(self) -> None:
        pass


class FakeTts:
    """A tone whose length grows with the sentence's word count."""

    name = "fake-tts"

    def __init__(
        self, *, ms_per_word: float = 120.0, delay_s: float = 0.0, fail_on: str | None = None
    ) -> None:
        self.ms_per_word = ms_per_word
        self.delay_s = delay_s
        self.fail_on = fail_on
        self.texts: list[str] = []

    async def synthesize(self, text: str) -> bytes:
        self.texts.append(text)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.fail_on is not None and self.fail_on in text:
            raise EngineError("fake tts: scripted failure")
        return tone(max(1, len(text.split())) * self.ms_per_word, freq=330.0)

    async def aclose(self) -> None:
        pass


def reply(*sentences: str, **extra: Any) -> list[dict[str, Any]]:
    """One scripted agent turn: the sentences, then any extra events by type."""
    events: list[dict[str, Any]] = [{"type": "text", "text": s} for s in sentences]
    for kind, data in extra.items():
        events.append({"type": kind, **data})
    return events


class FakeAgent:
    def __init__(self, turns: Iterable[list[dict[str, Any]]] = (), *, delay_s: float = 0.0) -> None:
        self.turns = deque(turns)
        self.delay_s = delay_s
        self.received: list[tuple[str, str]] = []
        self.heard_calls: list[tuple[str, str]] = []
        self.summaries: list[dict[str, Any]] = []
        self.forgotten: list[str] = []

    async def stream_turn(
        self,
        thread_id: str,
        text: str,
        *,
        channel: str,
        table_number: int | None,
        phone_hash: str | None = None,
        caller_phone: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        self.received.append((thread_id, text))
        self.caller_phone = caller_phone
        events = self.turns.popleft() if self.turns else reply("Ji, bataiye.")
        sentences = []
        done: dict[str, Any] = {"stage": "ordering", "cart": None, "order": None}
        for event in events:
            if event["type"] == "done":  # scripted: what the turn ends with
                done |= event
                continue
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            if event["type"] == "text":
                sentences.append(event["text"])
            yield event
        yield {
            "type": "done",
            "reply": " ".join(sentences),
            "language": "hinglish",
            **done,
        }

    async def heard(self, thread_id: str, text: str) -> dict[str, Any]:
        self.heard_calls.append((thread_id, text))
        return {"truncated": True, "readback_voided": False}

    async def summary(self, turns: list[dict[str, str]]) -> dict[str, Any] | None:
        return self.summaries.pop(0) if self.summaries else None

    async def forget(self, thread_id: str) -> None:
        self.forgotten.append(thread_id)

    async def retention(self, days: int) -> int:
        return 0

    async def aclose(self) -> None:
        pass


@dataclass
class FakeCall:
    pipeline: str
    channel: str
    table_number: int | None
    script_id: str | None = None
    line: str = "browser"
    consent: bool = False
    turns: list[tuple[str, str]] = field(default_factory=list)
    marks: list[dict[str, Any]] = field(default_factory=list)
    ended: dict[str, Any] | None = None
    summary: str | None = None


class FakeCalls:
    """Core's calls API in memory, with core's consent rule (I7)."""

    def __init__(self, dishes: Iterable[str] = ("Butter Naan", "Masala Chai")) -> None:
        self.calls: dict[str, FakeCall] = {}
        self.dishes = list(dishes)
        self.retention_paths: list[str] = []
        self.contact_for: list[tuple[str | None, str | None]] = []
        self.passes: set[str] = set()
        self.invites: dict[str, int] = {}  # code -> calls left

    def _open(self, call_id: str, *, needs_consent: bool) -> FakeCall:
        call = self.calls[call_id]
        if call.ended is not None:
            raise ServiceError("call: HTTP 409 CALL_ENDED")
        if needs_consent and not call.consent:
            raise ServiceError("call: HTTP 409 CONSENT_REQUIRED")
        return call

    async def create(
        self,
        *,
        pipeline: str,
        channel: str,
        table_number: int | None,
        script_id: str | None = None,
        line: str = "browser",
    ) -> str:
        call_id = str(uuid.uuid4())
        self.calls[call_id] = FakeCall(pipeline, channel, table_number, script_id, line)
        return call_id

    async def consent(self, call_id: str) -> None:
        self._open(call_id, needs_consent=False).consent = True

    async def turn(self, call_id: str, role: str, text: str) -> None:
        self._open(call_id, needs_consent=True).turns.append((role, text))

    async def marks(
        self, call_id: str, turn: int, marks: Mapping[str, float], *, truncated: bool
    ) -> None:
        call = self._open(call_id, needs_consent=True)
        call.marks.append({"turn": turn, "truncated": truncated, **marks})

    async def end(
        self,
        call_id: str,
        *,
        outcome: str,
        cart_id: str | None,
        recording_path: str | None,
        cost_estimate_paise: int | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        call = self._open(call_id, needs_consent=recording_path is not None)
        call.ended = {
            "outcome": outcome,
            "cart_id": cart_id,
            "recording_path": recording_path,
            "cost_estimate_paise": cost_estimate_paise,
            "usage": usage,
        }

    async def dish_names(self) -> list[str]:
        return list(self.dishes)

    async def register_contact(
        self,
        *,
        phone: str,
        whatsapp_consent: bool,
        cart_id: str | None = None,
        order_id: str | None = None,
    ) -> dict[str, Any]:
        self.contact_for.append((cart_id, order_id))
        if not whatsapp_consent:
            raise ServiceError("register contact: HTTP 422 CONSENT_REQUIRED")
        digits = "".join(ch for ch in phone if ch.isdigit())
        if len(digits) < 10:
            raise ServiceError("register contact: HTTP 422 INVALID_PHONE")
        return {
            "phone_hash": f"{digits:0>64}"[:64],
            "masked_phone": "*" * (len(digits) - 2) + digits[-2:],
            "whatsapp_consent": True,
        }

    async def retention(self) -> list[str]:
        return list(self.retention_paths)

    async def detail(self, call_id: str) -> dict[str, Any]:
        call = self.calls.get(call_id)
        if call is None:
            raise ServiceError("call: HTTP 404 CALL_NOT_FOUND", 404)
        return {
            "going_on": call.ended is None,
            "summary": call.summary,
            "usage": (call.ended or {}).get("usage"),
            "transcript": [
                {"seq": i, "role": role, "text": text} for i, (role, text) in enumerate(call.turns)
            ],
        }

    async def save_summary(
        self,
        call_id: str,
        *,
        summary: str,
        usage: dict[str, Any],
        cost_estimate_paise: int | None,
    ) -> None:
        call = self.calls[call_id]
        assert call.ended is not None
        call.summary = summary
        call.ended |= {"usage": usage, "cost_estimate_paise": cost_estimate_paise}

    async def delete(self, call_id: str) -> None:
        del self.calls[call_id]

    async def issue_pass(self, code: str) -> str:
        if not self.invites.get(code):
            raise ServiceError("demo pass: HTTP 429 DEMO_PAUSED", 429)
        self.invites[code] -= 1
        token = str(uuid.uuid4())
        self.passes.add(token)
        return token

    async def redeem_pass(self, token: str) -> None:
        if token not in self.passes:
            raise ServiceError("demo pass: HTTP 403 PASS_INVALID", 403)
        self.passes.remove(token)

    async def aclose(self) -> None:
        pass
