"""Integration tests against a real Postgres (TEST_DATABASE_URL). Never skipped in CI."""

from collections.abc import Callable

from fastapi.testclient import TestClient
from sqlalchemy import text

from orderbol_core.db import create_engine
from orderbol_core.main import create_app
from orderbol_core.settings import Settings


async def test_select_one(pg_dsn: str) -> None:
    engine = create_engine(pg_dsn)
    try:
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await engine.dispose()


async def test_pgvector_extension_is_available(pg_dsn: str) -> None:
    engine = create_engine(pg_dsn)
    try:
        async with engine.connect() as conn:
            row = await conn.execute(
                text("SELECT default_version FROM pg_available_extensions WHERE name = 'vector'")
            )
            assert row.scalar_one_or_none() is not None, "pgvector not installed in this Postgres"
            version = (await conn.execute(text("SHOW server_version_num"))).scalar_one()
            assert int(version) >= 170000, f"expected Postgres 17+, got {version}"
    finally:
        await engine.dispose()


def test_readyz_200_with_real_db(pg_dsn: str, make_settings: Callable[[str], Settings]) -> None:
    with TestClient(create_app(make_settings(pg_dsn))) as client:
        resp = client.get("/readyz")
    assert resp.status_code == 200, resp.text
    assert resp.json()["checks"] == {"postgres": "ok"}
