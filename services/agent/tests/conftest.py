"""Fixtures for agent tests: core (real app, real Postgres test database) behind the
real MCP server, reached in-process; the conversation graph checkpointed to the same
test database; a scripted fake LLM in place of a provider.
"""

import asyncio
import secrets
from collections.abc import AsyncIterator, Mapping
from typing import Any

import httpx2
import pytest
from agent_testkit import CHECKPOINT_SCHEMA, MODELS
from alembic import command
from core_testkit import FakeClock, alembic_config, drop_schema, reset_runtime_data
from fastapi import FastAPI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from mcp.server import MCPServer
from sqlalchemy.engine import make_url

from orderbol_agent.checkpoint import open_checkpointer
from orderbol_agent.llm import FakeLLM
from orderbol_agent.runner import Agent
from orderbol_core.main import create_app as create_core_app
from orderbol_core.seed import SeedRows, build_rows, load_menu
from orderbol_core.settings import Settings as CoreSettings
from orderbol_mcp.core_client import CoreClient
from orderbol_mcp.server import build_server
from orderbol_ordering.tools import InProcessMcp

CALLERS = ("gateway", "mcp", "agent", "voice")


def pytest_asyncio_loop_factories(config: pytest.Config, item: pytest.Item) -> Mapping[str, Any]:
    # psycopg's async mode (the checkpointer) needs a selector loop; on Windows the
    # default loop is the Proactor. Only this directory's tests are affected.
    return {"selector": asyncio.SelectorEventLoop}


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
def server(core: CoreClient) -> MCPServer:
    return build_server(core)


@pytest.fixture
async def saver(db: str) -> AsyncIterator[AsyncPostgresSaver]:
    async with open_checkpointer(db, CHECKPOINT_SCHEMA, max_size=4) as checkpointer:
        yield checkpointer


@pytest.fixture
def fake() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def agent(saver: AsyncPostgresSaver, fake: FakeLLM, server: MCPServer) -> Agent:
    return Agent(checkpointer=saver, llm=fake, models=MODELS, mcp=InProcessMcp(server))
