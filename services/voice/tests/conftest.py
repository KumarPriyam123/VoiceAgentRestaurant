"""Fixtures for pipeline B's tests: core (real app, real Postgres test database) behind
the real MCP server, reached in-process. Only tests that ask for them need Postgres."""

import asyncio
import secrets
from collections.abc import AsyncIterator

import httpx2
import pytest
from alembic import command
from core_testkit import alembic_config, drop_schema, reset_runtime_data
from fastapi import FastAPI
from sqlalchemy.engine import make_url

from orderbol_core.main import create_app as create_core_app
from orderbol_core.seed import SeedRows, build_rows, load_menu
from orderbol_core.settings import Settings as CoreSettings
from orderbol_mcp.core_client import CoreClient
from orderbol_mcp.server import build_server
from orderbol_ordering.tools import InProcessMcp
from orderbol_voice.clients import HttpCalls

CALLERS = ("gateway", "mcp", "agent", "voice")


@pytest.fixture(scope="session")
def tokens() -> dict[str, str]:
    return {name: secrets.token_hex(24) for name in CALLERS}


@pytest.fixture(scope="session")
def seed_rows() -> SeedRows:
    return build_rows(load_menu())


@pytest.fixture(scope="session")
def items(seed_rows: SeedRows) -> dict[str, str]:
    """Seeded dish ids by slug."""
    return {row["slug"]: str(row["id"]) for row in seed_rows.items}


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
async def core_app(
    core_dsn: str, seed_rows: SeedRows, tokens: dict[str, str]
) -> AsyncIterator[FastAPI]:
    await reset_runtime_data(core_dsn, seed_rows)
    app = create_core_app(
        CoreSettings(
            database_url=core_dsn,
            internal_token_gateway=tokens["gateway"],
            internal_token_mcp=tokens["mcp"],
            internal_token_agent=tokens["agent"],
            internal_token_voice=tokens["voice"],
            confirm_token_keys=f"k1:{secrets.token_hex(32)}",
            confirm_token_active_kid="k1",
            embedding_provider="none",
        )
    )
    yield app
    await app.state.engine.dispose()


@pytest.fixture
async def core(core_app: FastAPI, tokens: dict[str, str]) -> AsyncIterator[CoreClient]:
    client = CoreClient("http://core", tokens["mcp"], transport=httpx2.ASGITransport(app=core_app))
    yield client
    await client.aclose()


@pytest.fixture
def mcp(core: CoreClient) -> InProcessMcp:
    return InProcessMcp(build_server(core))


@pytest.fixture
def calls(core_app: FastAPI, tokens: dict[str, str]) -> HttpCalls:
    """Core's calls API as the voice service reaches it."""
    return HttpCalls("http://core", tokens["voice"], transport=httpx2.ASGITransport(app=core_app))


@pytest.fixture
async def staff_api(core_app: FastAPI, tokens: dict[str, str]) -> AsyncIterator[httpx2.AsyncClient]:
    """Core as the gateway sees it: orders, calls, staff requests."""
    async with httpx2.AsyncClient(
        base_url="http://core",
        headers={"authorization": f"Bearer {tokens['gateway']}"},
        transport=httpx2.ASGITransport(app=core_app),
    ) as client:
        yield client
