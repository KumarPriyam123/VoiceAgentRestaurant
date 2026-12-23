"""Preparing an empty managed Postgres (P13), as an administrator who is no superuser."""

import secrets
from collections.abc import AsyncIterator

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from orderbol_core.provision import Login, provision

pytestmark = pytest.mark.pg


@pytest.fixture
async def server(pg_dsn: str) -> AsyncIterator[tuple[Login, Login, str]]:
    """The superuser, an administrator like the one RDS gives (it may make roles and
    databases, nothing more), and a prefix for names."""
    url = make_url(pg_dsn)
    tag = secrets.token_hex(4)
    boss = Login(str(url.host), url.port or 5432, str(url.username), str(url.password))
    root = await boss.open("postgres")
    password = secrets.token_hex(12)
    await root.execute(f"CREATE ROLE t{tag}_admin LOGIN CREATEDB CREATEROLE PASSWORD '{password}'")
    try:
        yield boss, Login(boss.host, boss.port, f"t{tag}_admin", password), f"t{tag}"
    finally:
        for name in ("app", "n8n"):
            await root.execute(f"DROP DATABASE IF EXISTS t{tag}_{name} WITH (FORCE)")
        for name in ("app", "n8n", "admin"):
            await root.execute(f"DROP ROLE IF EXISTS t{tag}_{name}")
        await root.close()


async def test_roles_get_their_own_database_and_no_other(
    server: tuple[Login, Login, str],
) -> None:
    boss, admin, tag = server
    # RDS lets its administrator add these; on the test server only a superuser may.
    root = await boss.open("postgres")
    await root.execute(f"CREATE DATABASE {tag}_app OWNER {tag}_admin")
    await root.close()
    conn = await boss.open(f"{tag}_app")
    await conn.execute("CREATE EXTENSION vector")
    await conn.execute("CREATE EXTENSION pg_trgm")
    await conn.close()

    first, second = 'it\'s; a "password"', secrets.token_hex(12)
    app = (f"{tag}_app", first, f"{tag}_app")
    n8n = (f"{tag}_n8n", second, f"{tag}_n8n")
    await provision(admin, app=app, n8n=n8n, first_db="postgres")

    service = Login(admin.host, admin.port, app[0], first)
    conn = await service.open(app[2])
    await conn.execute("CREATE SCHEMA app CREATE TABLE app.t (v vector(3))")  # it owns the place
    await conn.close()
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await service.open(n8n[2])

    # Again, with a new password: the old one stops working and nothing is lost.
    changed = secrets.token_hex(12)
    await provision(admin, app=(app[0], changed, app[2]), n8n=n8n, first_db="postgres")
    with pytest.raises(asyncpg.InvalidPasswordError):
        await service.open(app[2])
    conn = await Login(admin.host, admin.port, app[0], changed).open(app[2])
    assert await conn.fetchval("SELECT count(*) FROM app.t") == 0
    await conn.close()
