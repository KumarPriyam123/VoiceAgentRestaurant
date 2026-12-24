"""A phone provider that speaks Exotel's Voicebot protocol over a real WebSocket.

What it does is what the provider's pages say: it plays what it is sent in order, sends a
mark back when the audio before it has been played, and forgets both on ``clear``.
https://developer.exotel.com/docs/agentstream/stream-voicebot-applet
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import numpy as np
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from orderbol_voice.audio import silence, tone
from orderbol_voice.phone_audio import downsample, mulaw_encode

KEY, TOKEN = secrets.token_hex(24), secrets.token_hex(24)
CALLER = "919876501234"
WAIT_S = 5.0


def basic(key: str = KEY, token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{key}:{token}".encode()).decode()}


class PhoneCall:
    def __init__(self, ws: ClientConnection, *, rate: int, mulaw: bool, playing: bool) -> None:
        self.ws = ws
        self.rate = rate
        self.mulaw = mulaw
        self.playing = playing  # False: nothing is played until ``play``
        self.queue: deque[tuple[str, Any]] = deque()  # audio and marks, not played yet
        self.log: list[tuple[str, Any]] = []  # everything received, in order
        self.cleared = asyncio.Event()
        self.closed = asyncio.Event()

    @classmethod
    @asynccontextmanager
    async def dial(
        cls,
        base: str,
        *,
        rate: int = 8000,
        mulaw: bool = False,
        playing: bool = True,
        caller: str = "+" + CALLER,
        headers: dict[str, str] | None = None,
    ) -> AsyncIterator[PhoneCall]:
        given = basic() if headers is None else headers
        async with connect(f"{base}/ws/phone", additional_headers=given) as ws:
            call = cls(ws, rate=rate, mulaw=mulaw, playing=playing)
            await call.send("connected")
            start = {
                "stream_sid": "stream-1",
                "call_sid": "call-1",
                "account_sid": "account-1",
                "from": caller,
                "to": "+918000000000",
                "media_format": {"encoding": "base64", "sample_rate": str(rate), "bit_rate": "1"},
            }
            await call.send("start", sequence_number=1, stream_sid="stream-1", start=start)
            reader = asyncio.create_task(call._read())
            try:
                await call.say(silence(20))
                yield call
            finally:
                await ws.close()  # the reader goes on: unread messages would hold up the close
                await asyncio.gather(reader, return_exceptions=True)

    async def send(self, event: str, **fields: Any) -> None:
        await self.ws.send(json.dumps({"event": event, **fields}))

    async def _read(self) -> None:
        try:
            await self._listen()
        except ConnectionClosed:
            pass  # with a code of its own: a refused call
        finally:
            self.closed.set()

    async def _listen(self) -> None:
        async for raw in self.ws:
            message = json.loads(raw)
            assert message["stream_sid"] == "stream-1"
            event = message["event"]
            value = None
            if event == "media":
                value = base64.b64decode(message["media"]["payload"], validate=True)
            elif event == "mark":
                value = message["mark"]["name"]
            self.log.append((event, value))
            if event == "clear":
                self.queue.clear()
                self.cleared.set()
            else:
                self.queue.append((event, value))
            if self.playing:
                await self.play()

    async def play(self, marks: int | None = None) -> None:
        """Play what is queued: all of it, or up to the given number of marks."""
        while self.queue and marks != 0:
            kind, value = self.queue.popleft()
            if kind == "mark":
                await self.send("mark", stream_sid="stream-1", mark={"name": value})
                marks = None if marks is None else marks - 1

    async def until(self, condition: Callable[[], object], wait_s: float = WAIT_S) -> None:
        async with asyncio.timeout(wait_s):
            while not condition():  # noqa: ASYNC110 - it may look at anything, not one event
                await asyncio.sleep(0.01)

    def encode(self, pcm: bytes) -> bytes:
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.int16)
        if self.rate == 8000:
            samples = downsample(samples)
        if self.mulaw:
            return mulaw_encode(samples).tobytes()
        return samples.astype("<i2").tobytes()

    async def say(self, pcm: bytes) -> None:
        """Send 16 kHz audio as the line's own 20 ms frames."""
        sound = self.encode(pcm)
        size = self.rate // 50 * (1 if self.mulaw else 2)
        for chunk, i in enumerate(range(0, len(sound), size), start=1):
            payload = base64.b64encode(sound[i : i + size]).decode()
            media = {"chunk": chunk, "timestamp": str(chunk * 20), "payload": payload}
            await self.send("media", stream_sid="stream-1", media=media)

    async def speak(self, speech_ms: float = 400, silence_ms: float = 800) -> None:
        await self.say(tone(speech_ms, freq=440.0) + silence(silence_ms))

    def received_ms(self) -> float:
        sound = b"".join(value for kind, value in self.log if kind == "media")
        return len(sound) / (self.rate / 1000 * (1 if self.mulaw else 2))
