"""Fixtures for MCP tests: the real core app on the test database behind the MCP server.

The MCP server talks to core over HTTP; here that HTTP goes through an in-process
ASGI transport to core's real app, routing and auth included, on the real
Postgres test database (``TEST_DATABASE_URL``, name ending in ``_test``).
"""

import asyncio
import secrets
from collections.abc import AsyncIterator

import httpx2
import pytest
from alembic import command
from core_testkit import FakeClock, alembic_config, drop_schema, reset_runtime_data
from fastapi import FastAPI
from mcp.server import MCPServer
from sqlalchemy.engine import make_url

from orderbol_core.main import create_app as create_core_app
from orderbol_core.seed import SeedRows, build_rows, load_menu
from orderbol_core.settings import Settings as CoreSettings
from orderbol_mcp.core_client import CoreClient
from orderbol_mcp.server import build_server

CALLERS = ("gateway", "mcp", "agent", "voice")


@pytest.fixture(scope="session")
def tokens() -> dict[str, str]:
    return {name: secrets.token_hex(24) for name in CALLERS}


@pytest.fixture(scope="session")
def seed_rows() -> SeedRows:
    return build_rows(load_menu())


@pytest.fixture(scope="session")
def core_dsn(pg_dsn: str, seed_rows: SeedRows) -> str:
    database = make_url(pg_dsn).database or ""
    if not database.endswith("_test"):
        pytest.fail(f"refusing to reset {database!r}: the test database name must end in _test")
    asyncio.run(drop_schema(pg_dsn))
    command.upgrade(alembic_config(pg_dsn), "head")
    asyncio.run(reset_runtime_data(pg_dsn, seed_rows))
    return pg_dsn


@pytest.fixture
async def db(core_dsn: str, seed_rows: SeedRows) -> str:
    await reset_runtime_data(core_dsn, seed_rows)
    return core_dsn


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def core_app(db: str, tokens: dict[str, str], clock: FakeClock) -> FastAPI:
    settings = CoreSettings(
        database_url=db,
        internal_token_gateway=tokens["gateway"],
        internal_token_mcp=tokens["mcp"],
        internal_token_agent=tokens["agent"],
        internal_token_voice=tokens["voice"],
        confirm_token_keys=f"k1:{secrets.token_hex(32)}",
        confirm_token_active_kid="k1",
        phone_hash_secret=secrets.token_hex(24),
        phone_encryption_key=secrets.token_hex(24),
        embedding_provider="none",
    )
    return create_core_app(settings, clock=clock)


@pytest.fixture
async def core(core_app: FastAPI, tokens: dict[str, str]) -> AsyncIterator[CoreClient]:
    client = CoreClient("http://core", tokens["mcp"], transport=httpx2.ASGITransport(app=core_app))
    yield client
    await client.aclose()
    await core_app.state.engine.dispose()


@pytest.fixture
async def staff(core_app: FastAPI, tokens: dict[str, str]) -> AsyncIterator[httpx2.AsyncClient]:
    """Core as the gateway (staff) sees it: marks dishes sold out."""
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=core_app),
        base_url="http://core",
        headers={"authorization": f"Bearer {tokens['gateway']}"},
    ) as client:
        yield client


@pytest.fixture
def server(core: CoreClient) -> MCPServer:
    return build_server(core)
