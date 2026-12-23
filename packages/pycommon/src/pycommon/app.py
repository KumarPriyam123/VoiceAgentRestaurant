"""FastAPI app factory pieces shared by every Python service."""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.telemetry import TelemetryConfig
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pycommon.log import call_id_var, configure_logging, request_id_var
from pycommon.settings import BaseServiceSettings
from pycommon.tracing import configure_tracing, server_span

REQUEST_ID_HEADER = "x-request-id"
CALL_ID_HEADER = "x-call-id"
# Accept caller-supplied ids only if they look like opaque ids; never log raw input.
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

access_log = logging.getLogger("orderbol.access")

ReadinessCheck = Callable[[], Awaitable[None]]


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            text: str = value.decode("latin-1")
            return text if _SAFE_ID_RE.match(text) else None
    return None


# FastAPI can trace requests itself. Ours does it instead (pycommon.tracing): it also joins
# a trace from a WebSocket's address, and it leaves query strings and exception texts out.
NO_TELEMETRY: TelemetryConfig = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "operation_spans": False,
    "auto_configure": False,  # never lets it add an exporter that does not redact
}


class RequestContextMiddleware:
    """Pure ASGI middleware: sets request_id / call_id, opens the request's span and
    writes one access log line.

    Works for HTTP and WebSocket scopes and never buffers the body, so streaming
    responses (SSE, audio) pass through untouched.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request_id = _header(scope, REQUEST_ID_HEADER.encode()) or uuid.uuid4().hex
        call_id = _header(scope, CALL_ID_HEADER.encode())
        rid_token = request_id_var.set(request_id)
        cid_token = call_id_var.set(call_id)
        started = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers = list(message.get("headers", []))
                headers.append((REQUEST_ID_HEADER.encode(), request_id.encode()))
                message["headers"] = headers
            await send(message)

        try:
            with server_span(scope) as current:
                await self.app(scope, receive, send_wrapper)
                if scope["type"] == "http":
                    current.set_attribute("http.response.status_code", status_code)
        finally:
            if scope["type"] == "http":
                access_log.info(
                    "request",
                    extra={
                        "method": scope.get("method"),
                        "path": scope.get("path"),
                        "status": status_code,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    },
                )
            request_id_var.reset(rid_token)
            call_id_var.reset(cid_token)


def create_base_app(
    *,
    service: str,
    settings: BaseServiceSettings,
    version: str = "0.1.0",
    readiness_checks: dict[str, ReadinessCheck] | None = None,
    **fastapi_kwargs: Any,
) -> FastAPI:
    """Create a FastAPI app with JSON logging, request ids, ``/healthz`` and ``/readyz``.

    ``/healthz`` is liveness only (the process answers). ``/readyz`` runs the
    given dependency checks and returns 503 if any fails.
    """
    configure_logging(service, settings.log_level)
    configure_tracing(service, settings)
    app = FastAPI(
        title=f"orderbol-{service}", version=version, telemetry=NO_TELEMETRY, **fastapi_kwargs
    )
    app.add_middleware(RequestContextMiddleware)
    checks = dict(readiness_checks or {})

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": service}

    @app.get("/readyz", tags=["ops"])
    async def readyz() -> JSONResponse:
        results: dict[str, str] = {}
        ok = True
        for name, check in checks.items():
            try:
                await check()
                results[name] = "ok"
            except Exception as exc:  # report, never raise, from a readiness probe
                ok = False
                results[name] = f"error: {type(exc).__name__}"
                logging.getLogger("orderbol.readyz").warning(
                    "readiness check failed", extra={"check": name, "error": repr(exc)}
                )
        return JSONResponse(
            {"status": "ok" if ok else "unavailable", "service": service, "checks": results},
            status_code=200 if ok else 503,
        )

    return app
