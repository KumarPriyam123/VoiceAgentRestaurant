"""Mcp service entrypoint: ``uvicorn orderbol_mcp.main:create_app --factory``.

Serves the MCP server over Streamable HTTP at ``/mcp`` for other services.
Each request needs an internal bearer token from an accepted caller (agent,
voice). ``/healthz`` and ``/readyz`` stay open for probes.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

from orderbol_mcp.core_client import CoreClient
from orderbol_mcp.server import build_server
from orderbol_mcp.settings import Settings
from pycommon.app import create_base_app
from pycommon.auth import InternalAuth

SERVICE = "mcp"


class BearerAuth:
    """Pure ASGI guard: only callers with a known internal token reach the MCP app."""

    def __init__(self, app: ASGIApp, auth: InternalAuth) -> None:
        self.app = app
        self.auth = auth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        header = next(
            (v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"authorization"),
            None,
        )
        caller = self.auth.identify(header)
        if caller is None:
            body = json.dumps({"error": "missing or invalid internal token"}).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b"Bearer"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        scope.setdefault("state", {})["internal_caller"] = caller
        await self.app(scope, receive, send)


def create_app(
    settings: Settings | None = None,
    *,
    core: CoreClient | None = None,
    server: MCPServer | None = None,
) -> FastAPI:
    settings = settings or Settings()  # values come from the environment
    auth = InternalAuth(settings.caller_tokens())
    if not auth.callers:
        raise ValueError("no MCP callers configured: set INTERNAL_TOKEN_AGENT or _VOICE")
    core = core or CoreClient(settings.core_url, settings.internal_token_mcp.get_secret_value())
    server = server or build_server(core)
    security = TransportSecuritySettings(allowed_hosts=settings.allowed_hosts(), allowed_origins=[])
    mcp_app = server.streamable_http_app(transport_security=security)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # A mounted app's own lifespan never runs: the host app starts the manager.
        async with server.session_manager.run():
            yield
        await core.aclose()

    app = create_base_app(service=SERVICE, settings=settings, lifespan=lifespan)
    app.mount("/", BearerAuth(mcp_app, auth))
    return app
