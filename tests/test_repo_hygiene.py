"""Guards against CRLF scripts, committed secrets and containers running as root."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

LF_PATTERNS = ("*.sh", "*.py", "Dockerfile", "*.yml", "*.yaml")
SERVICE_DIRS = (
    "services/core",
    "services/mcp",
    "services/agent",
    "services/voice",
    "services/gateway",
    "apps/web",
)


def _git(repo_root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo_root, capture_output=True, text=True, check=True
    ).stdout


@pytest.mark.parametrize(
    "path",
    ["scripts/dev.sh", "x/y.py", "services/core/Dockerfile", "infra/docker-compose.yml", "a.yaml"],
)
def test_gitattributes_forces_lf(repo_root: Path, path: str) -> None:
    out = _git(repo_root, "check-attr", "eol", "--", path)
    assert out.strip().endswith("eol: lf"), out


def test_no_crlf_in_lf_files(git_ls_eol: list[tuple[str, str, str]]) -> None:
    bad = [
        path
        for index_eol, work_eol, path in git_ls_eol
        if any(Path(path).match(p) for p in LF_PATTERNS) and "crlf" in (index_eol, work_eol)
    ]
    assert bad == []


@pytest.mark.parametrize(
    "path",
    [".env", ".env.local", "data/recordings/a.wav", "evals/results/raw/x.json", "m.safetensors"],
)
def test_sensitive_paths_are_ignored(repo_root: Path, path: str) -> None:
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", path], cwd=repo_root, check=False
    )
    assert result.returncode == 0, f"{path} is not gitignored"


def test_env_example_is_not_ignored(repo_root: Path) -> None:
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", ".env.example"], cwd=repo_root, check=False
    )
    assert result.returncode == 1


def test_scripts_are_executable_in_git(repo_root: Path) -> None:
    rows = _git(repo_root, "ls-files", "-s", "--", ":(glob)scripts/*.sh").splitlines()
    assert rows, "no scripts tracked"
    assert [r for r in rows if not r.startswith("100755")] == []


@pytest.mark.parametrize("service", SERVICE_DIRS)
def test_dockerfile_is_multistage_nonroot_with_healthcheck(repo_root: Path, service: str) -> None:
    text = (repo_root / service / "Dockerfile").read_text(encoding="utf-8")
    assert len(re.findall(r"^FROM ", text, re.MULTILINE)) >= 2, "not multi-stage"
    users = re.findall(r"^USER\s+(\S+)", text, re.MULTILINE)
    assert users, "no USER instruction"
    assert users[-1] not in {"root", "0", "0:0"}, "final stage runs as root"
    assert re.search(r"^HEALTHCHECK ", text, re.MULTILINE), "no HEALTHCHECK"
    assert not re.search(r"^FROM \S+:latest", text, re.MULTILINE), "unpinned base image"


def test_every_workflow_file_is_valid_and_pins_its_actions(repo_root: Path) -> None:
    files = sorted((repo_root / ".github/workflows").glob("*.yml"))
    assert files
    for file in files:
        text = file.read_text(encoding="utf-8")
        assert yaml.safe_load(text)["jobs"], file.name
        for action in re.findall(r"uses: (\S+)", text):
            assert re.search(r"@[0-9a-f]{40}$", action), f"{file.name}: {action}"
