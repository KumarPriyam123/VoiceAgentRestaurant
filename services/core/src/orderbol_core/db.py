"""Database engine helpers. Async only (no sync drivers inside async code)."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def async_dsn(dsn: str) -> str:
    """Turn a plain ``postgresql://`` DSN into SQLAlchemy's asyncpg form."""
    url = make_url(dsn)
    if url.get_backend_name() != "postgresql":
        raise ValueError("DATABASE_URL must be a postgresql:// URL")
    return url.set(drivername="postgresql+asyncpg").render_as_string(hide_password=False)


def create_engine(dsn: str) -> AsyncEngine:
    return create_async_engine(async_dsn(dsn), pool_pre_ping=True, pool_size=5, max_overflow=5)


async def ping(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
