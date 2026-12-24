"""Conversation checkpoints in Postgres (LangGraph ``AsyncPostgresSaver``).

Docs: https://docs.langchain.com/oss/python/langgraph/persistence (Postgres
checkpointer, ``setup()``). The tables live in their own schema (``langgraph`` by
default) through the connection's ``search_path``; core's ``app`` schema is never
touched. psycopg's async mode needs a selector event loop on Windows (see
``docs/HANDOFF.md``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def conninfo(database_url: str) -> str:
    """A SQLAlchemy-style URL as a libpq one (``postgresql+asyncpg://`` → ``postgresql://``)."""
    scheme, sep, rest = database_url.partition("://")
    return f"{scheme.split('+', 1)[0]}{sep}{rest}"


@asynccontextmanager
async def open_checkpointer(
    database_url: str, schema: str = "langgraph", *, max_size: int = 10
) -> AsyncIterator[AsyncPostgresSaver]:
    dsn = conninfo(database_url)
    async with await AsyncConnection.connect(dsn, autocommit=True) as conn:
        await conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
    pool: AsyncConnectionPool[AsyncConnection[dict[str, object]]] = AsyncConnectionPool(
        dsn,
        min_size=1,
        max_size=max_size,
        open=False,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={schema}",
        },
    )
    await pool.open(wait=True)
    try:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
    finally:
        await pool.close()


async def forget_older_than(saver: BaseCheckpointSaver[Any], days: int) -> int:
    """Delete conversations whose last turn is more than ``days`` old (I7: they hold what
    guests said). Memory kept in this process ends with it, so there is nothing to do."""
    if not isinstance(saver, AsyncPostgresSaver):
        return 0
    assert isinstance(saver.conn, AsyncConnectionPool)
    async with saver.conn.connection() as conn:
        found = await conn.execute(
            "SELECT thread_id FROM checkpoints GROUP BY thread_id"
            " HAVING max((checkpoint->>'ts')::timestamptz) < now() - make_interval(days => %s)",
            (days,),
        )
        threads = [row["thread_id"] for row in await found.fetchall()]
    for thread_id in threads:
        await saver.adelete_thread(thread_id)
    return len(threads)
