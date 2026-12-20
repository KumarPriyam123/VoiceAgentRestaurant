"""Shared fixtures for core tests.

Database tests run against ``TEST_DATABASE_URL``, whose database name must end
in ``_test``. Once per session the schema ``app`` is dropped, the Alembic
migrations are applied and the seed is loaded. Before each test the runtime
tables are truncated and the seed is re-applied (resetting prices and
availability), so tests never see each other's carts or orders.
"""

import asyncio
import secrets
from collections.abc import AsyncIterator, Callable

import httpx2
import pytest
from alembic import command
from core_testkit import Api, FakeClock, alembic_config, drop_schema, reset_runtime_data
from fastapi import FastAPI
from sqlalchemy.engine import make_url

from orderbol_core.main import create_app
from orderbol_core.seed import SeedRows, build_rows, load_menu
from orderbol_core.settings import Settings

CALLERS = ("gateway", "mcp", "agent", "voice")

MakeSettings = Callable[[str], Settings]


@pytest.fixture(scope="session")
def tokens() -> dict[str, str]:
    return {name: secrets.token_hex(24) for name in CALLERS}


@pytest.fixture(scope="session")
def confirm_key() -> str:
    return secrets.token_hex(32)


@pytest.fixture(scope="session")
def make_settings(tokens: dict[str, str], confirm_key: str) -> MakeSettings:
    phone_hash_secret = secrets.token_hex(24)
    phone_encryption_key = secrets.token_hex(24)

    def _make(database_url: str) -> Settings:
        return Settings(
            database_url=database_url,
            internal_token_gateway=tokens["gateway"],
            internal_token_mcp=tokens["mcp"],
            internal_token_agent=tokens["agent"],
            internal_token_voice=tokens["voice"],
            confirm_token_keys=f"k1:{confirm_key}",
            confirm_token_active_kid="k1",
            phone_hash_secret=phone_hash_secret,
            phone_encryption_key=phone_encryption_key,
            # Hermetic: never the downloaded model or a paid API. Search tests
            # inject a fake embedder where they need the vector path.
            embedding_provider="none",
        )

    return _make


@pytest.fixture
def offline_settings(make_settings: MakeSettings) -> Settings:
    """Settings pointing at a closed port: for tests that must not touch a database."""
    return make_settings("postgresql://nobody:nothing@127.0.0.1:1/none")


# ---------- database ----------


@pytest.fixture(scope="session")
def seed_rows() -> SeedRows:
    return build_rows(load_menu())


@pytest.fixture(scope="session")
def core_dsn(pg_dsn: str, seed_rows: SeedRows) -> str:
    """The test database, migrated to head and seeded."""
    database = make_url(pg_dsn).database or ""
    if not database.endswith("_test"):
        pytest.fail(f"refusing to reset {database!r}: the test database name must end in _test")
    asyncio.run(drop_schema(pg_dsn))
    command.upgrade(alembic_config(pg_dsn), "head")
    asyncio.run(reset_runtime_data(pg_dsn, seed_rows))
    return pg_dsn


@pytest.fixture(scope="session")
def migrate() -> Callable[[str, str], None]:
    """``migrate(dsn, "head")`` / ``migrate(dsn, "base")`` through Alembic."""

    def _migrate(dsn: str, target: str) -> None:
        cfg = alembic_config(dsn)
        if target == "base":
            command.downgrade(cfg, "base")
        else:
            command.upgrade(cfg, target)

    return _migrate


@pytest.fixture(scope="session")
def reseed(seed_rows: SeedRows) -> Callable[[str], None]:
    """Synchronous reset of runtime data and seed (for sync tests)."""

    def _reseed(dsn: str) -> None:
        asyncio.run(reset_runtime_data(dsn, seed_rows))

    return _reseed


@pytest.fixture
async def db(core_dsn: str, seed_rows: SeedRows) -> str:
    """A clean, seeded database for one test."""
    await reset_runtime_data(core_dsn, seed_rows)
    return core_dsn


# ---------- app and client ----------


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def app(db: str, make_settings: MakeSettings, clock: FakeClock) -> FastAPI:
    return create_app(make_settings(db), clock=clock)


@pytest.fixture
async def api(app: FastAPI, tokens: dict[str, str]) -> AsyncIterator[Api]:
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://core") as client:
        yield Api(client, tokens)
    await app.state.engine.dispose()
