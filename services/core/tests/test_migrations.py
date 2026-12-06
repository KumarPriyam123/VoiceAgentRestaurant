"""Migrations: the schema they build matches the code's metadata, and they reverse."""

import asyncio
from collections.abc import Callable, Iterator

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Column, MetaData, Text, text
from sqlalchemy.engine import Connection

from orderbol_core.db import create_engine
from orderbol_core.schema import SCHEMA, metadata


def _include_name(name: str | None, type_: str, _: object) -> bool:
    return name == SCHEMA if type_ == "schema" else True


def _diff(conn: Connection, target: MetaData = metadata) -> list[object]:
    context = MigrationContext.configure(
        conn,
        opts={
            "include_schemas": True,
            "include_name": _include_name,
            "version_table_schema": SCHEMA,
            "compare_type": True,
            "compare_server_default": True,
        },
    )
    return list(compare_metadata(context, target))


async def _schema_diff(dsn: str, target: MetaData = metadata) -> list[object]:
    engine = create_engine(dsn)
    try:
        async with engine.connect() as conn:
            return await conn.run_sync(_diff, target)
    finally:
        await engine.dispose()


async def _app_tables(dsn: str) -> set[str]:
    engine = create_engine(dsn)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = :s"), {"s": SCHEMA}
            )
            return {r[0] for r in rows}
    finally:
        await engine.dispose()


def test_migrated_schema_matches_metadata(core_dsn: str) -> None:
    assert asyncio.run(_schema_diff(core_dsn)) == []


def test_parity_check_detects_a_missing_migration(core_dsn: str) -> None:
    # Guard against a vacuous comparison: a column only in code must show up.
    changed = MetaData(schema=SCHEMA, naming_convention=metadata.naming_convention)
    for table in metadata.sorted_tables:
        table.to_metadata(changed)
    changed.tables[f"{SCHEMA}.carts"].append_column(Column("spare", Text, nullable=True))
    diff = asyncio.run(_schema_diff(core_dsn, changed))
    assert any("spare" in repr(d) for d in diff)


Migrate = Callable[[str, str], None]


@pytest.fixture
def restore_schema(core_dsn: str, migrate: Migrate, reseed: Callable[[str], None]) -> Iterator[str]:
    yield core_dsn
    migrate(core_dsn, "head")
    reseed(core_dsn)


def test_downgrade_then_upgrade_roundtrip(restore_schema: str, migrate: Migrate) -> None:
    dsn = restore_schema
    migrate(dsn, "base")
    assert asyncio.run(_app_tables(dsn)) == {"alembic_version"}
    migrate(dsn, "head")
    expected = {"alembic_version", *(table.name for table in metadata.sorted_tables)}
    assert asyncio.run(_app_tables(dsn)) == expected
