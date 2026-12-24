"""A real uvicorn server in the test's event loop and a scripted browser guest."""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI
from websockets.asyncio.client import ClientConnection, connect
from websockets.typing import Origin

from orderbol_voice.audio import FRAME_BYTES, silence, tone
from orderbol_voice.settings import Settings

ORIGIN = "http://localhost:3000"
WAIT_S = 5.0


def settings(recordings: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "internal_token_voice": secrets.token_hex(24),
        "voice_recordings_dir": str(recordings),
        "voice_model_dir": str(recordings / "no-models"),
        "sarvam_api_key": "",
        "elevenlabs_api_key": "",
        "openai_api_key": "",
    }
    return Settings(**{**values, **overrides})


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncIterator[str]:
    """Serve ``app`` on a free local port; yields the ws:// base URL."""
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def frames(pcm: bytes) -> list[bytes]:
    return [pcm[i : i + FRAME_BYTES] for i in range(0, len(pcm), FRAME_BYTES)]


class Guest:
    """A browser: sends 20 ms PCM16 frames and playback reports, reads events."""

    def __init__(self, ws: ClientConnection) -> None:
        self.ws = ws
        self.events: list[dict[str, Any]] = []
        self.audio: dict[int, dict[str, Any]] = {}

    @classmethod
    @asynccontextmanager
    async def call(
        cls,
        base: str,
        *,
        table: int | None = 3,
        origin: str = ORIGIN,
        path: str = "/ws/call",
        traceparent: str | None = None,
        demo_pass: str | None = None,
    ) -> AsyncIterator[Guest]:
        given = {"table": table, "traceparent": traceparent, "pass": demo_pass}
        query = "?" + urlencode({k: v for k, v in given.items() if v is not None})
        async with connect(f"{base}{path}{query}", origin=Origin(origin)) as ws:
            yield cls(ws)

    async def recv(self, wait_s: float = WAIT_S) -> dict[str, Any]:
        raw = await asyncio.wait_for(self.ws.recv(), wait_s)
        assert isinstance(raw, str), "audio arrived without its header"
        event: dict[str, Any] = json.loads(raw)
        if event["type"] == "audio":
            pcm = await asyncio.wait_for(self.ws.recv(), wait_s)
            assert isinstance(pcm, bytes)
            assert len(pcm) == event["bytes"]
            event["pcm"] = pcm
            self.audio[event["seq"]] = event
        self.events.append(event)
        return event

    async def until(
        self, event_type: str, /, wait_s: float = WAIT_S, **match: Any
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        while True:
            event = await self.recv(max(0.01, deadline - loop.time()))
            if event["type"] == event_type and all(event.get(k) == v for k, v in match.items()):
                return event

    async def send(self, message: dict[str, Any]) -> None:
        await self.ws.send(json.dumps(message))

    async def played(self, seq: int, state: str = "done", played_ms: float = 0.0) -> None:
        if state in ("done", "stopped"):
            await self.send({"type": "playback", "seq": seq, "state": "started", "played_ms": 0})
        await self.send({"type": "playback", "seq": seq, "state": state, "played_ms": played_ms})

    async def consent(self) -> dict[str, Any]:
        """Hear the notice to the end, then the greeting."""
        await self.until("session")
        notice = await self.until("audio", kind="notice")
        await self.played(notice["seq"])
        await self.until("consent")
        greeting = await self.until("audio", kind="reply")
        await self.played(greeting["seq"])
        await self.until("agent_state", state="listening")
        return greeting

    async def speak(
        self, speech_ms: float = 400, silence_ms: float = 800, *, pace_s: float = 0.0
    ) -> None:
        for frame in frames(tone(speech_ms, freq=220.0) + silence(silence_ms)):
            await self.ws.send(frame)
            if pace_s:
                await asyncio.sleep(pace_s)
