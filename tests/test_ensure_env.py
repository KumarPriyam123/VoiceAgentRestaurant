"""ensure_env: creates .env once, later appends keys new in .env.example, never rewrites.

Runs a copy of scripts/lib/common.sh inside a temporary repo layout, because the
helper works on the .env next to the scripts folder it was loaded from.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

EXAMPLE_V1 = """# comment
APP_ENV=dev
SECRET_A=__SECRET_A__
DSN=postgresql://u:__SECRET_A__@127.0.0.1/db
"""

EXAMPLE_V2 = (
    EXAMPLE_V1
    + """NEW_PLAIN=hello
NEW_SECRET=k1:__NEW_SECRET__
"""
)


@pytest.fixture
def fake_repo(tmp_path: Path, repo_root: Path) -> Path:
    lib = tmp_path / "scripts" / "lib"
    lib.mkdir(parents=True)
    shutil.copy(repo_root / "scripts" / "lib" / "common.sh", lib / "common.sh")
    return tmp_path


def _ensure(bash: str, root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [bash, "-c", "source scripts/lib/common.sh && ensure_env"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def _env(root: Path) -> dict[str, str]:
    pairs = {}
    for line in (root / ".env").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            pairs[key] = value
    return pairs


def test_creates_then_appends_new_keys_only(bash: str, fake_repo: Path) -> None:
    (fake_repo / ".env.example").write_bytes(EXAMPLE_V1.encode())
    assert _ensure(bash, fake_repo).returncode == 0
    first = _env(fake_repo)
    secret = first["SECRET_A"]
    assert len(secret) == 48
    assert first["DSN"] == f"postgresql://u:{secret}@127.0.0.1/db"

    # A value the developer changed by hand must survive.
    env_file = fake_repo / ".env"
    env_file.write_bytes(env_file.read_bytes().replace(b"APP_ENV=dev", b"APP_ENV=staging"))
    (fake_repo / ".env.example").write_bytes(EXAMPLE_V2.encode())
    result = _ensure(bash, fake_repo)
    assert result.returncode == 0, result.stderr
    assert "NEW_PLAIN NEW_SECRET" in result.stdout
    second = _env(fake_repo)
    assert second["APP_ENV"] == "staging"
    assert second["SECRET_A"] == secret
    assert second["NEW_PLAIN"] == "hello"
    assert second["NEW_SECRET"].startswith("k1:")
    assert len(second["NEW_SECRET"]) == 3 + 48
    assert b"\r" not in env_file.read_bytes()

    # Nothing new: nothing changes.
    before = env_file.read_bytes()
    assert _ensure(bash, fake_repo).returncode == 0
    assert env_file.read_bytes() == before
