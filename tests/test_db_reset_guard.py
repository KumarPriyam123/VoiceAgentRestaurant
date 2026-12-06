"""scripts/db-reset.sh refuses every DSN that is not a local database."""

import subprocess
from pathlib import Path

import pytest

from orderbol_core.dev.db_reset import UnsafeDsnError, check_local_dsn

REMOTE = "postgresql://u:p@db.example.com/x"


@pytest.mark.parametrize(
    "dsn",
    [
        REMOTE,
        "postgresql://u:p@10.0.0.5:5432/orderbol",
        "postgresql://u:p@localhost.example.com/orderbol",
        "postgresql://u:p@localhost:5432/orderbol?host=db.example.com",
        "postgresql://u:p@localhost:5432/orderbol?hostaddr=10.1.1.1",
        "postgresql://u:p@localhost:5432/orderbol?service=prod",
        "postgresql://u:p@localhost,db.example.com/orderbol",
        "postgresql://u:p@/orderbol",
        "postgresql:///orderbol",
        "mysql://u:p@localhost/orderbol",
        "postgresql://u:p@localhost/postgres",
        'postgresql://u:p@localhost/x";DROP',
    ],
)
def test_unsafe_dsns_are_refused(dsn: str) -> None:
    with pytest.raises(UnsafeDsnError):
        check_local_dsn(dsn)


@pytest.mark.parametrize(
    ("dsn", "name"),
    [
        ("postgresql://u:p@localhost:55432/orderbol", "orderbol"),
        ("postgresql://u:p@127.0.0.1/orderbol_test", "orderbol_test"),
        ("postgresql+asyncpg://u:p@[::1]:5432/dev_db", "dev_db"),
    ],
)
def test_local_dsns_are_allowed(dsn: str, name: str) -> None:
    assert check_local_dsn(dsn) == name


def test_prod_app_env_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    with pytest.raises(UnsafeDsnError, match="prod"):
        check_local_dsn("postgresql://u:p@localhost/orderbol")


def _run(bash: str, repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [bash, "scripts/db-reset.sh", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_script_refuses_remote_dsn(bash: str, repo_root: Path) -> None:
    result = _run(bash, repo_root, REMOTE)
    assert result.returncode != 0
    assert "refusing" in result.stderr
    assert "db.example.com" in result.stderr


def test_script_check_only_accepts_local_dsn(bash: str, repo_root: Path) -> None:
    result = _run(bash, repo_root, "--check-only", "postgresql://u:p@localhost:55432/orderbol")
    assert result.returncode == 0, result.stderr
    assert "ok to reset" in result.stdout
