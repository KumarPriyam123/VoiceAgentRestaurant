import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def bash() -> str:
    """Path to a real bash. On Windows prefer Git Bash, never WSL's System32 shim."""
    candidates = [shutil.which("bash")]
    if os.name == "nt":
        candidates = [
            *(c for c in candidates if c and "system32" not in c.lower()),
            r"C:\Program Files\Git\bin\bash.exe",
        ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    pytest.fail("bash not found: scripts cannot be tested")


@pytest.fixture(scope="session")
def git_ls_eol(repo_root: Path) -> list[tuple[str, str, str]]:
    out = subprocess.run(
        ["git", "ls-files", "--eol"], cwd=repo_root, capture_output=True, text=True, check=True
    ).stdout
    rows = []
    for line in out.splitlines():
        meta, _, path = line.partition("\t")
        index_eol, work_eol, *_ = meta.split()
        rows.append((index_eol, work_eol, path))
    return rows
