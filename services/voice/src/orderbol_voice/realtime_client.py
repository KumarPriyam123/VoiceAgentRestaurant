"""OpenAI's realtime voice API as the server uses it: create a WebRTC call from the
browser's SDP offer, attach to it over a WebSocket (the sideband), hang it up.

The API key is used only here. The browser gets an SDP answer and nothing else: no
key, no client secret, no call id.

- Create a call: https://developers.openai.com/api/docs/guides/voice-webrtc?api=realtime
- Sideband: https://developers.openai.com/api/docs/guides/voice-server-controls?api=realtime
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

log = logging.getLogger("orderbol.voice")

OPENAI_URL = "https://api.openai.com"
TIMEOUT_S = 15.0
ATTACH_DELAYS_S = (0.0, 0.2, 0.4, 0.8, 1.6, 3.0)
MAX_EVENT_BYTES = 4 * 1024 * 1024
_CALL_ID = re.compile(r"/v1/realtime/calls/(rtc_[A-Za-z0-9_-]{1,128})$")


class RealtimeError(RuntimeError):
    pass


@dataclass(frozen=True)
class CreatedCall:
    call_id: str
    answer_sdp: str


class Sideband(Protocol):
    """The server's own connection to a running call."""

    async def send(self, event: dict[str, Any]) -> None: ...

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]: ...


class _WsSideband:
    def __init__(self, ws: ClientConnection) -> None:
        self._ws = ws

    async def send(self, event: dict[str, Any]) -> None:
        try:
            await self._ws.send(json.dumps(event, ensure_ascii=False))
        except ConnectionClosed as exc:
            raise RealtimeError("realtime sideband: connection closed") from exc

    async def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        try:
            async for raw in self._ws:
                event = json.loads(raw)
                if isinstance(event, dict) and isinstance(event.get("type"), str):
                    yield event
        except ConnectionClosed as exc:
            raise RealtimeError("realtime sideband: connection lost") from exc


class RealtimeClient:
    def __init__(self, api_key: str, *, base_url: str = OPENAI_URL) -> None:
        self._headers = {"authorization": f"Bearer {api_key}"}
        self._base = base_url.rstrip("/")
        self._http = httpx2.AsyncClient(
            base_url=self._base, headers=self._headers, timeout=TIMEOUT_S
        )

    async def create_call(self, offer_sdp: str, session: dict[str, Any]) -> CreatedCall:
        """Start a call for the browser's offer. The call id comes from the API's own
        ``Location`` header, never from the browser."""
        try:
            resp = await self._http.post(
                "/v1/realtime/calls",
                files={
                    "sdp": (None, offer_sdp, "application/sdp"),
                    "session": (None, json.dumps(session), "application/json"),
                },
            )
        except httpx2.HTTPError as exc:
            raise RealtimeError(f"realtime call: {type(exc).__name__}") from exc
        if resp.status_code not in (200, 201):
            raise RealtimeError(f"realtime call: HTTP {resp.status_code}")
        match = _CALL_ID.search(resp.headers.get("location", ""))
        if match is None:
            raise RealtimeError("realtime call: the response names no call id")
        return CreatedCall(match.group(1), resp.text)

    async def hangup(self, call_id: str) -> None:
        try:
            resp = await self._http.post(f"/v1/realtime/calls/{call_id}/hangup")
        except httpx2.HTTPError as exc:
            raise RealtimeError(f"realtime hangup: {type(exc).__name__}") from exc
        if resp.status_code >= 400 and resp.status_code != 404:  # 404: already over
            raise RealtimeError(f"realtime hangup: HTTP {resp.status_code}")

    @asynccontextmanager
    async def attach(self, call_id: str) -> AsyncIterator[Sideband]:
        """Attach to a call this service created. Retries while the call is new."""
        url = f"{self._base.replace('http', 'ws', 1)}/v1/realtime?call_id={call_id}"
        ws: ClientConnection | None = None
        problem: Exception | None = None
        for delay in ATTACH_DELAYS_S:
            await asyncio.sleep(delay)
            try:
                ws = await connect(url, additional_headers=self._headers, max_size=MAX_EVENT_BYTES)
                break
            except InvalidStatus as exc:
                problem = exc
                if exc.response.status_code in (401, 403):
                    break
            except (InvalidHandshake, OSError, TimeoutError) as exc:
                problem = exc
        if ws is None:
            raise RealtimeError(f"realtime sideband: {type(problem).__name__}") from problem
        try:
            yield _WsSideband(ws)
        finally:
            await ws.close()

    async def aclose(self) -> None:
        await self._http.aclose()
