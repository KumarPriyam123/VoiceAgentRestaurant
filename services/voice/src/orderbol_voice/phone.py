"""A phone call as a guest call of pipeline A (P15).

Exotel's Voicebot applet opens one WebSocket per call and speaks JSON: base64 audio in both
directions, ``mark`` to learn what the caller has heard, ``clear`` to cut a reply short.
``PhoneSocket`` translates that to what a browser and the call session say to each other
(docs/voice-protocol.md). A phone call is therefore consented to, interrupted, recorded and
limited by the same code as any other.

Protocol: https://developer.exotel.com/docs/agentstream/stream-voicebot-applet
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import json
import logging
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError

from orderbol_voice.audio import FRAME_MS, MAX_CLIENT_FRAME_BYTES, SAMPLE_RATE, ms_of
from orderbol_voice.phone_audio import (
    LINE_RATE,
    Upsampler,
    downsample,
    mulaw_decode,
    mulaw_encode,
)

log = logging.getLogger("orderbol.voice")

CHUNK_MS = 100  # Exotel's advice; also how exactly we know what the caller has heard
AHEAD_MS = 1000  # sent but not yet played: far ahead of playback Exotel drops audio
MAX_MESSAGE = 64_000  # characters; one 20 ms frame is about 600
MARK = re.compile(r"(\d{1,6}):(\d{1,7})")  # segment, milliseconds played
INDIAN_MOBILE = re.compile(r"(?:\+?91|0)?([6-9]\d{9})")

Message = dict[str, Any]


class PhoneLineError(ValueError):
    """The provider's stream is not what this service can speak."""


def authorised(header: str | None, key: str, token: str) -> bool:
    """HTTP Basic, as Exotel sends it for ``wss://<key>:<token>@…``."""
    expected = "Basic " + base64.b64encode(f"{key}:{token}".encode()).decode()
    return hmac.compare_digest((header or "").encode(), expected.encode())


def caller_number(shown: str) -> str | None:
    """91XXXXXXXXXX, or None if it is withheld or not an Indian mobile number.

    Not the parser for spoken numbers: that one looks for ten digits anywhere, and would
    turn a number from Singapore into the Indian number of a stranger.
    """
    match = INDIAN_MOBILE.fullmatch(re.sub(r"[\s-]", "", shown))
    return f"91{match[1]}" if match else None


# ---------- the start of a call ----------


class _Format(BaseModel):
    sample_rate: int = LINE_RATE


class _Start(BaseModel):
    stream_sid: str = Field(min_length=1, max_length=200)
    caller: str = Field("", alias="from", max_length=40)
    media_format: _Format = _Format()


@dataclass(frozen=True)
class Line:
    stream_sid: str
    rate: int
    mulaw: bool
    # 91XXXXXXXXXX. In memory only, until the caller agrees to be written to (I7).
    caller: str | None = field(default=None, repr=False)

    def decode(self, payload: bytes) -> np.ndarray[Any, np.dtype[np.int16]]:
        if self.mulaw:
            return mulaw_decode(np.frombuffer(payload, dtype=np.uint8))
        return np.frombuffer(payload[: len(payload) // 2 * 2], dtype="<i2").astype(np.int16)

    def encode(self, pcm: bytes) -> bytes:
        """A segment of ours as the line wants it, filled up to whole frames."""
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.int16)
        if self.rate == LINE_RATE:
            samples = downsample(samples)
        frame = self.rate * FRAME_MS // 1000
        samples = np.pad(samples, (0, -len(samples) % frame))
        if self.mulaw:
            return bytes(mulaw_encode(samples).tobytes())
        return bytes(samples.astype("<i2").tobytes())

    def bytes_for(self, ms: int) -> int:
        return self.rate * ms // 1000 * (1 if self.mulaw else 2)


def _parse(raw: Any) -> Message:
    text = raw.get("text")
    if not isinstance(text, str) or len(text) > MAX_MESSAGE:
        return {}
    try:
        message = json.loads(text)
    except ValueError:
        return {}
    return message if isinstance(message, dict) else {}


def _payload(message: Message) -> bytes:
    media = message.get("media")
    try:
        return base64.b64decode(media["payload"], validate=True) if media else b""
    except (KeyError, TypeError, binascii.Error):
        return b""


async def open_line(ws: WebSocket) -> Line:
    """Read up to the first audio. Exotel's pages disagree on whether the default is raw
    PCM or mu-law, and the stream does not say; the size of a 20 ms frame does."""
    start: _Start | None = None
    while True:
        raw = await ws.receive()
        if raw["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(raw.get("code", 1005))
        message = _parse(raw)
        if message.get("event") == "stop":
            raise WebSocketDisconnect(1000)
        if message.get("event") == "start":
            try:
                start = _Start.model_validate(message.get("start"))
            except ValidationError as exc:
                raise PhoneLineError("the start message is incomplete") from exc
        elif message.get("event") == "media" and start is not None:
            break
    rate, size = start.media_format.sample_rate, len(_payload(message))
    if rate not in (LINE_RATE, SAMPLE_RATE):
        raise PhoneLineError(f"{rate} Hz is not supported")
    samples = rate * FRAME_MS // 1000
    mulaw = rate == LINE_RATE and size == samples
    if not mulaw and (size == 0 or size % (2 * samples)):
        raise PhoneLineError(f"{size} bytes are no 20 ms frames of {rate} Hz audio")
    return Line(start.stream_sid, rate, mulaw, caller_number(start.caller))


# ---------- the call ----------


@dataclass
class _Playing:
    seq: int
    duration_ms: float
    data: bytes
    sent: int = 0  # bytes
    sent_ms: int = 0
    heard_ms: int = 0


class PhoneSocket:
    """The provider's WebSocket, dressed up as the browser's."""

    def __init__(self, ws: WebSocket, line: Line) -> None:
        self._ws = ws
        self.line = line
        self._upsampler = Upsampler() if line.rate == LINE_RATE else None
        self._header: Message = {}
        self._playing: dict[int, _Playing] = {}  # in order; not yet played to the end
        self._stopped_turn: object = None
        self._for_session: deque[Message] = deque()
        self._report = asyncio.Event()
        self._more = asyncio.Event()  # something to play, or room to send it
        self._reading: asyncio.Task[Any] | None = None
        self._player: asyncio.Task[None] | None = None
        self._sending = asyncio.Lock()

    async def accept(self) -> None:
        """The connection was accepted before the call could be known; start to play."""
        self._player = asyncio.create_task(self._play())

    async def close(self, code: int = 1000) -> None:
        tasks = [t for t in (self._player, self._reading) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._ws.close(code)

    # ---------- from the caller ----------

    async def receive(self) -> Message:
        while not self._for_session:
            if self._reading is None:
                self._reading = asyncio.create_task(self._ws.receive())
            self._report.clear()
            report = asyncio.create_task(self._report.wait())
            try:
                await asyncio.wait({self._reading, report}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                report.cancel()
            if self._reading.done():
                raw, self._reading = self._reading.result(), None
                self._translate(raw)
        return self._for_session.popleft()

    def _translate(self, raw: Any) -> None:
        if raw["type"] == "websocket.disconnect":
            self._hang_up()
            return
        message = _parse(raw)
        event = message.get("event")
        if event == "media":
            samples = self.line.decode(_payload(message))
            if self._upsampler is not None:
                samples = self._upsampler.feed(samples)
            pcm = samples.astype("<i2").tobytes()
            for i in range(0, len(pcm), MAX_CLIENT_FRAME_BYTES):
                self._tell_session(bytes=pcm[i : i + MAX_CLIENT_FRAME_BYTES])
        elif event == "mark":
            mark = message.get("mark")
            self._heard(str(mark.get("name")) if isinstance(mark, dict) else "")
        elif event == "stop":
            self._hang_up()

    def _tell_session(self, **content: Any) -> None:
        self._for_session.append({"type": "websocket.receive", **content})

    def _hang_up(self) -> None:
        self._for_session.append({"type": "websocket.disconnect", "code": 1000})
        self._report.set()

    def _playback(self, seq: int, state: str, played_ms: float) -> None:
        report = {"type": "playback", "seq": seq, "state": state, "played_ms": played_ms}
        self._tell_session(text=json.dumps(report))
        self._report.set()

    def _heard(self, name: str) -> None:
        """A mark came back: everything before it has been played."""
        match = MARK.fullmatch(name)
        segment = self._playing.get(int(match[1])) if match else None
        if match is None or segment is None:
            return
        if segment.heard_ms == 0:
            self._playback(segment.seq, "started", 0)
        segment.heard_ms = max(segment.heard_ms, int(match[2]))
        if segment.heard_ms >= segment.duration_ms:
            del self._playing[segment.seq]
            self._playback(segment.seq, "done", segment.duration_ms)
        self._more.set()

    # ---------- to the caller ----------

    async def send_json(self, data: Any) -> None:
        """Of what the session tells a browser, a phone needs the audio and the stop."""
        if data["type"] == "audio":
            self._header = data
        elif data["type"] == "stop_audio":
            self._stopped_turn = data["turn"]
            stopped = list(self._playing.values())
            self._playing.clear()
            await self._tell_provider({"event": "clear"})
            for segment in stopped:
                self._playback(segment.seq, "stopped", segment.heard_ms)

    async def send_bytes(self, data: bytes) -> None:
        seq, turn = int(self._header["seq"]), self._header["turn"]
        if turn is not None and turn == self._stopped_turn:
            self._playback(seq, "stopped", 0)
        elif not data:
            self._playback(seq, "done", 0)
        else:
            self._playing[seq] = _Playing(seq, ms_of(len(data)), self.line.encode(data))
            self._more.set()

    async def _tell_provider(self, *messages: Message, of: _Playing | None = None) -> None:
        async with self._sending:
            if of is not None and of.seq not in self._playing:
                return  # cut short while this piece waited: nothing may follow a "clear"
            try:
                for message in messages:
                    await self._ws.send_text(
                        json.dumps({**message, "stream_sid": self.line.stream_sid})
                    )
            except (WebSocketDisconnect, RuntimeError, OSError):
                self._hang_up()

    def _next(self) -> _Playing | None:
        """The segment to send from, unless enough is waiting at the provider."""
        if sum(s.sent_ms - s.heard_ms for s in self._playing.values()) >= AHEAD_MS:
            return None
        return next((s for s in self._playing.values() if s.sent < len(s.data)), None)

    async def _play(self) -> None:
        while True:
            segment = self._next()
            if segment is None:
                self._more.clear()
                await self._more.wait()
                continue
            # The first piece is one frame, so that the start is reported when it is heard.
            ms = CHUNK_MS if segment.sent else FRAME_MS
            piece = segment.data[segment.sent : segment.sent + self.line.bytes_for(ms)]
            segment.sent += len(piece)
            segment.sent_ms += ms
            name = f"{segment.seq}:{segment.sent_ms}"
            payload = base64.b64encode(piece).decode()
            await self._tell_provider(
                {"event": "media", "media": {"payload": payload}},
                {"event": "mark", "mark": {"name": name}},
                of=segment,
            )
