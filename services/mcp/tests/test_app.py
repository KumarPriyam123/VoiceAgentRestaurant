"""The HTTP service: probes, bearer auth on /mcp, Host allowlist, and a real
Streamable HTTP session through to core."""

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from orderbol_mcp.core_client import CoreClient
from orderbol_mcp.main import create_app
from orderbol_mcp.server import build_server
from orderbol_mcp.settings import Settings

BASE = "http://127.0.0.1:8002"


def _settings(**extra: str) -> Settings:
    return Settings(
        internal_token_mcp=secrets.token_hex(24),
        internal_token_agent=secrets.token_hex(24),
        **extra,  # type: ignore[arg-type]
    )


def test_healthz() -> None:
    with TestClient(create_app(_settings())) as client:
        resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "service": "mcp"}


def test_settings_require_internal_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INTERNAL_TOKEN_MCP", raising=False)
    with pytest.raises(ValidationError):
        Settings()  # type: ignore[call-arg]


def test_http_service_needs_at_least_one_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("INTERNAL_TOKEN_AGENT", "INTERNAL_TOKEN_VOICE"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="no MCP callers"):
        create_app(Settings(internal_token_mcp=secrets.token_hex(24)))


@asynccontextmanager
async def _serve(app: FastAPI, **headers: str) -> AsyncIterator[httpx2.AsyncClient]:
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=BASE,
            headers=headers,
            timeout=httpx2.Timeout(30.0, read=300.0),
        ) as http,
    ):
        yield http


PROBE = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


@pytest.mark.parametrize(
    "authorization", [None, "Bearer wrong-token-0123456789abcdef0123456789", "Basic x"]
)
async def test_mcp_endpoint_refuses_unknown_callers(authorization: str | None) -> None:
    settings = _settings()
    app = create_app(settings)
    headers = dict(MCP_HEADERS)
    if authorization:
        headers["authorization"] = authorization
    async with _serve(app) as http:
        resp = await http.post("/mcp", json=PROBE, headers=headers)
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"


async def test_mcp_endpoint_refuses_a_foreign_host_header() -> None:
    settings = _settings()
    app = create_app(settings)
    token = settings.internal_token_agent.get_secret_value()  # type: ignore[union-attr]
    async with _serve(app) as http:
        resp = await http.post(
            "/mcp",
            json=PROBE,
            headers={**MCP_HEADERS, "authorization": f"Bearer {token}", "host": "evil.example"},
        )
    assert resp.status_code == 421


async def test_streamable_http_session_reaches_core(core: CoreClient) -> None:
    settings = _settings()
    app = create_app(settings, core=core, server=build_server(core))
    token = settings.internal_token_agent.get_secret_value()  # type: ignore[union-attr]
    async with _serve(app, authorization=f"Bearer {token}") as http:
        transport = streamable_http_client(f"{BASE}/mcp", http_client=http)
        async with Client(transport) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            assert "place_order" in names
            cart = await client.call_tool("create_cart", {"channel": "takeaway"})
            assert not cart.is_error
            assert cart.structured_content is not None
            assert cart.structured_content["version"] == 1
