"""A fake of OpenAI's realtime API over real HTTP and WebSockets, with a scripted model.

It keeps the parts of the real API's behaviour this service relies on, as documented in
https://developers.openai.com/api/reference/resources/realtime: a call is created from
an SDP offer and named by the ``Location`` header; every connection to the session (the
sideband, and the browser's data channel) can send every client event; each response is
one scripted entry; speech interrupts the model; with ``create_response`` on, the end of
speech starts a response.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from voice_testkit import Guest, serve

API_KEY = "sk-test-not-a-real-key-0123456789"
ANSWER_SDP = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=answer\r\n"
OFFER_SDP = "v=0\r\no=- 2 2 IN IP4 127.0.0.1\r\ns=offer\r\n"


@dataclass(frozen=True)
class Say:
    text: str
    play_s: float = 0.02  # how long the guest's speaker takes to play it


@dataclass(frozen=True)
class Call:
    """Function calls in one response. Arguments may be made from the session's items."""

    calls: tuple[tuple[str, dict[str, Any] | Callable[[FakeSession], dict[str, Any]]], ...]


def call(name: str, args: Any = None) -> Call:
    return Call(((name, args if args is not None else {}),))


USAGE = {
    "input_token_details": {
        "text_tokens": 100,
        "audio_tokens": 20,
        "cached_tokens": 60,
        "cached_tokens_details": {"text_tokens": 60, "audio_tokens": 0},
    },
    "output_token_details": {"text_tokens": 10, "audio_tokens": 40},
}


def _merge(into: dict[str, Any], update: dict[str, Any]) -> None:
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(into.get(key), dict):
            _merge(into[key], value)
        else:
            into[key] = value


@dataclass
class FakeSession:
    call_id: str
    config: dict[str, Any]
    offer: str
    script: deque[Say | Call]
    created_config: dict[str, Any] = field(default_factory=dict)
    received: list[dict[str, Any]] = field(default_factory=list)  # from the sideband
    items: list[dict[str, Any]] = field(default_factory=list)
    responses: int = 0
    hung_up: bool = False
    attached: asyncio.Event = field(default_factory=asyncio.Event)
    _socket: WebSocket | None = None
    _n: int = 0
    _active: str | None = None
    _playing: str | None = None
    _task: asyncio.Task[None] | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}_{self._n}"

    async def emit(self, kind: str, **fields: Any) -> None:
        if self._socket is not None:
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await self._socket.send_json({"type": kind, "event_id": self._id("e"), **fields})

    # ---------- client events, from the server's sideband or the browser ----------

    async def apply(self, event: dict[str, Any]) -> None:
        kind = event["type"]
        if kind == "session.update":
            _merge(self.config, event["session"])
            await self.emit("session.updated", session=self.config)
        elif kind == "conversation.item.create":
            item = {"id": self._id("item"), **event["item"]}
            self.items.append(item)
            await self.emit("conversation.item.added", item=item)
        elif kind == "response.create":
            if self._active is not None:
                await self.emit("error", error={"code": "conversation_already_has_active_response"})
            else:
                self.respond()
        elif kind == "response.cancel":
            if self._active is None:
                await self.emit("error", error={"code": "response_cancel_not_active"})
            else:
                await self._interrupt()
        elif kind == "output_audio_buffer.clear":
            await self._interrupt()

    data_channel = apply  # what the browser can do with the session it shares

    # ---------- the model ----------

    def respond(self) -> None:
        entry = self.script.popleft() if self.script else Say("Ji, aur kuch?")
        self.responses += 1
        self._active = self._id("resp")
        self._task = asyncio.create_task(self._run(self._active, entry))

    async def _run(self, rid: str, entry: Say | Call) -> None:
        await self.emit("response.created", response={"id": rid, "status": "in_progress"})
        output: list[dict[str, Any]] = []
        if isinstance(entry, Say):
            self._playing = rid
            half = len(entry.text) // 2
            for part in (entry.text[:half], entry.text[half:]):
                await self.emit(
                    "response.output_audio_transcript.delta", response_id=rid, delta=part
                )
            await self.emit("output_audio_buffer.started", response_id=rid)
            await self.emit(
                "response.output_audio_transcript.done", response_id=rid, transcript=entry.text
            )
        else:
            for name, args in entry.calls:
                value = args(self) if callable(args) else args
                output.append(
                    {
                        "id": self._id("item"),
                        "type": "function_call",
                        "status": "completed",
                        "name": name,
                        "call_id": self._id("call"),
                        "arguments": json.dumps(value),
                    }
                )
            self.items.extend(output)
        self._active = None
        await self.emit(
            "response.done",
            response={"id": rid, "status": "completed", "output": output, "usage": USAGE},
        )
        if isinstance(entry, Say):
            await asyncio.sleep(entry.play_s)
            self._playing = None
            await self.emit("output_audio_buffer.stopped", response_id=rid)

    async def _interrupt(self) -> None:
        task, rid, active = self._task, self._playing or self._active, self._active
        if rid is None:
            return
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._active = self._playing = None
        if active is not None:
            await self.emit(
                "response.done",
                response={"id": rid, "status": "cancelled", "output": [], "usage": USAGE},
            )
        await self.emit("output_audio_buffer.cleared", response_id=rid)

    # ---------- the guest ----------

    async def guest_starts(self) -> str:
        item = self._id("item")
        await self.emit(
            "input_audio_buffer.speech_started", item_id=item, audio_start_ms=self._n * 1000
        )
        await self._interrupt()
        return item

    async def guest_stops(
        self, item: str, text: str | None, *, transcript_after_s: float = 0.0
    ) -> None:
        """The end of a stretch of speech. ``text=None``: its transcription failed."""
        start = int(item.rsplit("_", 1)[1]) * 1000
        await self.emit("input_audio_buffer.speech_stopped", item_id=item, audio_end_ms=start + 800)
        self.items.append({"id": item, "type": "message", "role": "user"})
        detection = self.config["audio"]["input"]["turn_detection"]
        if detection and detection["create_response"]:
            self.respond()
        await asyncio.sleep(transcript_after_s)
        kind = "conversation.item.input_audio_transcription."
        if text is None:
            await self.emit(kind + "failed", item_id=item, error={"code": "audio_unintelligible"})
        else:
            await self.emit(kind + "completed", item_id=item, transcript=text)

    async def guest_says(self, text: str | None, *, transcript_after_s: float = 0.0) -> None:
        item = await self.guest_starts()
        await asyncio.sleep(0.01)
        await self.guest_stops(item, text, transcript_after_s=transcript_after_s)

    # ---------- what the server told the model ----------

    @property
    def outputs(self) -> list[dict[str, Any]]:
        """Function results the server returned, decoded."""
        return [json.loads(i["output"]) for i in self.items if i["type"] == "function_call_output"]

    @property
    def notes(self) -> list[str]:
        return [
            i["content"][0]["text"]
            for i in self.items
            if i["type"] == "message" and i.get("role") == "system"
        ]


class FakeOpenAi:
    def __init__(self, *script: Say | Call, create_delay_s: float = 0.0) -> None:
        self.script = deque(script)
        self.create_delay_s = create_delay_s
        self.sessions: list[FakeSession] = []
        self.app = FastAPI()
        self.app.post("/v1/realtime/calls")(self._create)
        self.app.post("/v1/realtime/calls/{call_id}/hangup")(self._hangup)
        self.app.websocket("/v1/realtime")(self._attach)

    @property
    def session(self) -> FakeSession:
        return self.sessions[-1]

    async def _create(self, request: Request) -> Response:
        if request.headers.get("authorization") != f"Bearer {API_KEY}":
            return Response(status_code=401)
        form = await request.form()
        config = json.loads(str(form["session"]))
        session = FakeSession(
            f"rtc_{len(self.sessions) + 1}", config, str(form["sdp"]), self.script
        )
        session.created_config = json.loads(str(form["session"]))
        self.sessions.append(session)
        await asyncio.sleep(self.create_delay_s)
        return Response(
            ANSWER_SDP,
            status_code=201,
            media_type="application/sdp",
            headers={"location": f"/v1/realtime/calls/{session.call_id}"},
        )

    def _find(self, call_id: str) -> FakeSession | None:
        return next((s for s in self.sessions if s.call_id == call_id), None)

    async def _hangup(self, call_id: str, request: Request) -> Response:
        session = self._find(call_id)
        if session is None or request.headers.get("authorization") != f"Bearer {API_KEY}":
            return Response(status_code=404)
        session.hung_up = True
        return Response(status_code=200)

    async def _attach(self, ws: WebSocket, call_id: str) -> None:
        session = self._find(call_id)
        if session is None or ws.headers.get("authorization") != f"Bearer {API_KEY}":
            await ws.close(1008)
            return
        await ws.accept()
        session._socket = ws
        session.attached.set()
        await session.emit("session.created", session=session.config)
        with contextlib.suppress(WebSocketDisconnect):
            while True:
                event = await ws.receive_json()
                session.received.append(event)
                await session.apply(event)
        session._socket = None

    async def drop_sideband(self) -> None:
        assert self.session._socket is not None
        await self.session._socket.close(1011)

    @asynccontextmanager
    async def serve(self) -> AsyncIterator[str]:
        async with serve(self.app) as base:
            yield base.replace("ws://", "http://")


async def connect_guest(guest: Guest, openai: FakeOpenAi) -> FakeSession:
    """Hear the notice, connect, and hear the model's greeting."""
    notice = await guest.until("audio", kind="notice")
    await guest.played(notice["seq"])
    await guest.until("consent")
    await guest.send({"type": "offer", "sdp": OFFER_SDP})
    answer = await guest.until("answer")
    assert answer["sdp"] == ANSWER_SDP
    await guest.send({"type": "connected"})
    await guest.until("caption")
    await guest.until("agent_state", state="listening")
    return openai.session
