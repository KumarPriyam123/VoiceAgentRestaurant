"""Drop and recreate a local database (``scripts/db-reset.sh``).

Safety first: the DSN must name an explicit loopback host. libpq-style query
parameters that can redirect the connection (``host``, ``hostaddr``,
``service``) are refused, as is ``APP_ENV=prod``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from urllib.parse import parse_qs, urlsplit

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_REDIRECTING_PARAMS = frozenset({"host", "hostaddr", "service", "servicefile"})
_DB_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


class UnsafeDsnError(ValueError):
    """The DSN could reach something other than a local database."""


def check_local_dsn(dsn: str) -> str:
    """Return the database name if ``dsn`` is safe to reset; raise otherwise."""
    if os.environ.get("APP_ENV", "").lower() == "prod":
        raise UnsafeDsnError("APP_ENV=prod")
    parts = urlsplit(dsn)
    scheme = parts.scheme.split("+", 1)[0]
    if scheme not in {"postgresql", "postgres"}:
        raise UnsafeDsnError(f"not a postgres URL (scheme {parts.scheme!r})")
    if "," in parts.netloc:
        raise UnsafeDsnError("multiple hosts are not allowed")
    host = parts.hostname
    if host is None:
        raise UnsafeDsnError("no host in DSN (socket or PGHOST connections are not allowed)")
    if host not in LOCAL_HOSTS:
        raise UnsafeDsnError(f"host {host!r} is not local")
    redirecting = _REDIRECTING_PARAMS & {k.lower() for k in parse_qs(parts.query)}
    if redirecting:
        raise UnsafeDsnError(f"query parameters may redirect the connection: {sorted(redirecting)}")
    name = parts.path.lstrip("/")
    if not _DB_NAME_RE.match(name):
        raise UnsafeDsnError(f"unexpected database name {name!r}")
    if name in {"postgres", "template0", "template1"}:
        raise UnsafeDsnError(f"refusing to reset system database {name!r}")
    return name


async def reset(dsn: str, name: str) -> None:
    import asyncpg

    parts = urlsplit(dsn)
    admin_dsn = parts._replace(scheme="postgresql", path="/postgres").geturl()
    conn = await asyncpg.connect(admin_dsn, timeout=10)
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            name,
        )
        # name is validated by _DB_NAME_RE; identifiers cannot be bound as parameters.
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="db-reset")
    parser.add_argument("--check-only", action="store_true", help="only run the safety check")
    parser.add_argument("dsn")
    args = parser.parse_args(argv)
    try:
        name = check_local_dsn(args.dsn)
    except UnsafeDsnError as exc:
        sys.stderr.write(f"db-reset: refusing: {exc}\n")
        return 2
    if args.check_only:
        sys.stdout.write(f"db-reset: ok to reset local database {name!r}\n")
        return 0
    asyncio.run(reset(args.dsn, name))
    sys.stdout.write(f"db-reset: recreated local database {name!r}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
