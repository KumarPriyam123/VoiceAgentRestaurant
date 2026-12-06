"""Pytest plugin: Postgres-backed tests never pass by silently skipping.

Tests that need Postgres request the ``pg_dsn`` fixture (they are marked ``pg``
automatically) or carry ``@pytest.mark.pg``.

* ``TEST_DATABASE_URL`` unset or unreachable: the test is skipped, unless
  ``REQUIRE_PG=1``, in which case it fails.
* With ``REQUIRE_PG=1``, any skip of a ``pg`` test, whatever its cause, is
  reported as a failure.
* With ``REQUIRE_PG=1``, a session in which no ``pg`` test passed fails.

``scripts/test.sh`` and CI always set ``REQUIRE_PG=1``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import Any

import pytest
from pydantic_settings import BaseSettings, SettingsConfigDict

PG_MARKER = "pg"
_CONNECT_TIMEOUT_S = 5.0
_PASSED_KEY = pytest.StashKey[int]()
_COLLECTED_KEY = pytest.StashKey[int]()


class PgTestSettings(BaseSettings):
    """Environment read by the test plugin (listed in ``.env.example``)."""

    model_config = SettingsConfigDict(env_file=None, case_sensitive=False, extra="ignore")

    test_database_url: str | None = None
    require_pg: bool = False


def _settings() -> PgTestSettings:
    return PgTestSettings()


def _unavailable(reason: str) -> None:
    if _settings().require_pg:
        pytest.fail(f"REQUIRE_PG=1 and Postgres is unavailable: {reason}", pytrace=False)
    pytest.skip(f"Postgres unavailable: {reason}")


async def _probe(dsn: str) -> None:
    import asyncpg

    conn = await asyncpg.connect(dsn, timeout=_CONNECT_TIMEOUT_S)
    try:
        await conn.fetchval("SELECT 1")
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def pg_dsn() -> str:
    """A reachable Postgres DSN (``postgresql://...``) for integration tests."""
    dsn = _settings().test_database_url
    if not dsn:
        _unavailable("TEST_DATABASE_URL is not set")
        raise AssertionError("unreachable")  # pragma: no cover
    try:
        asyncio.run(_probe(dsn))
    except Exception as exc:
        _unavailable(f"cannot connect ({type(exc).__name__})")
    return dsn


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", f"{PG_MARKER}: needs a real Postgres; must not skip when REQUIRE_PG=1"
    )
    config.stash[_PASSED_KEY] = 0
    config.stash[_COLLECTED_KEY] = 0


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    count = 0
    for item in items:
        if "pg_dsn" in getattr(item, "fixturenames", ()):
            item.add_marker(PG_MARKER)
        if item.get_closest_marker(PG_MARKER) is not None:
            count += 1
    config.stash[_COLLECTED_KEY] = count


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, Any, pytest.TestReport]:
    report: pytest.TestReport = yield
    if item.get_closest_marker(PG_MARKER) is None:
        return report
    if report.skipped and not hasattr(report, "wasxfail") and _settings().require_pg:
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr
        report.outcome = "failed"
        report.longrepr = f"REQUIRE_PG=1 but a Postgres test was skipped: {reason}"
    elif report.when == "call" and report.passed:
        item.config.stash[_PASSED_KEY] += 1
    return report


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not _settings().require_pg or session.testscollected == 0:
        return
    if session.config.stash[_PASSED_KEY] == 0 and exitstatus == pytest.ExitCode.OK:
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(
                "REQUIRE_PG=1 but no Postgres test passed in this session", red=True
            )
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
