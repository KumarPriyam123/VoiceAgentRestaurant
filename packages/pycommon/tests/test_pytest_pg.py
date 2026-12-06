"""Proves the guard: a Postgres test that would skip fails when REQUIRE_PG=1.

Each case runs an inner pytest session in a subprocess with a controlled
environment, so the outer session's database settings do not leak in.
"""

import pytest

UNREACHABLE = "postgresql://nobody:nothing@127.0.0.1:1/none"

USES_FIXTURE = """
def test_needs_db(pg_dsn):
    assert pg_dsn
"""

MARKED_AND_SKIPS = """
import pytest

@pytest.mark.pg
def test_marked_pg_skips_for_another_reason():
    pytest.skip("some other reason")
"""

NOT_PG = """
import pytest

def test_plain_skip():
    pytest.skip("not a db test")
"""


def _env(monkeypatch: pytest.MonkeyPatch, *, require: str | None, url: str | None) -> None:
    for name, value in (("REQUIRE_PG", require), ("TEST_DATABASE_URL", url)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


def test_unreachable_db_skips_without_require_pg(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(monkeypatch, require=None, url=UNREACHABLE)
    pytester.makepyfile(USES_FIXTURE)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(skipped=1)


def test_unreachable_db_fails_with_require_pg(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(monkeypatch, require="1", url=UNREACHABLE)
    pytester.makepyfile(USES_FIXTURE)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret != 0
    result.stdout.fnmatch_lines(["*REQUIRE_PG=1*"])
    assert result.parseoutcomes().get("skipped", 0) == 0


def test_missing_dsn_fails_with_require_pg(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(monkeypatch, require="1", url=None)
    pytester.makepyfile(USES_FIXTURE)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret != 0
    result.stdout.fnmatch_lines(["*TEST_DATABASE_URL is not set*"])


def test_any_skip_of_marked_pg_test_fails_with_require_pg(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(monkeypatch, require="1", url=UNREACHABLE)
    pytester.makepyfile(MARKED_AND_SKIPS)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)


def test_non_pg_skip_is_untouched_but_session_needs_a_pg_pass(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(monkeypatch, require="1", url=UNREACHABLE)
    pytester.makepyfile(NOT_PG)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(skipped=1)
    # No Postgres test passed, so REQUIRE_PG=1 still fails the session.
    assert result.ret != 0
    result.stdout.fnmatch_lines(["*no Postgres test passed*"])
