"""Prepare an empty managed Postgres, as its administrator (P13). Safe to run again.

Usage: ``python -m orderbol_core.provision``. It makes what ``infra/postgres/init`` makes
in the local stack: the role and database the services use (named by ``DATABASE_URL``),
the extensions the menu search needs, and n8n's own role and database. The services
themselves never see the administrator's password.
"""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass

import asyncpg
from sqlalchemy.engine import make_url

N8N = "n8n"
EXTENSIONS = ("vector", "pg_trgm")


@dataclass(frozen=True)
class Login:
    host: str
    port: int
    user: str
    password: str

    async def open(self, database: str) -> asyncpg.Connection:
        # TLS settings come from PGSSLMODE and PGSSLROOTCERT.
        return await asyncpg.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            database=database,
            timeout=30,
        )


async def _quoted(conn: asyncpg.Connection, template: str, *values: str) -> str:
    """DDL takes no parameters, so Postgres itself quotes the values."""
    places = ", ".join(f"${i}::text" for i in range(2, len(values) + 2))
    statement: str = await conn.fetchval(f"SELECT format($1, {places})", template, *values)
    return statement


async def _role(conn: asyncpg.Connection, name: str, password: str) -> None:
    exists = await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", name)
    verb = "ALTER" if exists else "CREATE"
    await conn.execute(await _quoted(conn, f"{verb} ROLE %I LOGIN PASSWORD %L", name, password))


async def _database(conn: asyncpg.Connection, name: str, owner: str) -> None:
    if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
        await conn.execute(await _quoted(conn, "CREATE DATABASE %I", name))
    # An administrator who is no superuser may only give away what it could also be given.
    await conn.execute(await _quoted(conn, "GRANT %I TO CURRENT_USER", owner))
    await conn.execute(await _quoted(conn, "ALTER DATABASE %I OWNER TO %I", name, owner))
    # By default every role may connect to every database.
    await conn.execute(await _quoted(conn, "REVOKE CONNECT ON DATABASE %I FROM PUBLIC", name))


async def provision(
    admin: Login, *, app: tuple[str, str, str], n8n: tuple[str, str, str], first_db: str
) -> None:
    """``app`` and ``n8n`` are (role, password, database)."""
    conn = await admin.open(first_db)
    try:
        for role, password, database in (app, n8n):
            await _role(conn, role, password)
            await _database(conn, database, role)
    finally:
        await conn.close()
    conn = await admin.open(app[2])
    try:
        for extension in EXTENSIONS:
            await conn.execute(f"CREATE EXTENSION IF NOT EXISTS {extension}")
    finally:
        await conn.close()


async def main() -> None:
    url = make_url(os.environ["DATABASE_URL"])
    if not (url.host and url.username and url.password and url.database):
        raise SystemExit("DATABASE_URL must name a host, a user, a password and a database")
    admin = Login(
        url.host,
        url.port or 5432,
        os.environ["PROVISION_ADMIN_USER"],
        os.environ["PROVISION_ADMIN_PASSWORD"],
    )
    await provision(
        admin,
        app=(url.username, str(url.password), url.database),
        n8n=(N8N, os.environ["N8N_DB_PASSWORD"], N8N),
        first_db="postgres",
    )
    sys.stdout.write("database roles, databases and extensions are ready\n")


if __name__ == "__main__":
    asyncio.run(main())
