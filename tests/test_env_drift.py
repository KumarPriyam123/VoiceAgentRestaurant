"""`.env.example` lists exactly the keys that settings, compose and tests read (I10).

Consumers: every Python service's Settings, the evals Settings, the pytest Postgres plugin, the
TypeScript services' zod schemas (printed by `pnpm run env:keys`), and the
`${VAR}` interpolations in infra/docker-compose.yml.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic_settings import BaseSettings

from orderbol_agent.settings import Settings as AgentSettings
from orderbol_core.settings import Settings as CoreSettings
from orderbol_evals.settings import Settings as EvalsSettings
from orderbol_mcp.settings import Settings as McpSettings
from orderbol_voice.settings import Settings as VoiceSettings
from pycommon.settings import env_var_names
from pycommon.testing.pytest_pg import PgTestSettings

PY_SETTINGS: dict[str, type[BaseSettings]] = {
    "core": CoreSettings,
    "mcp": McpSettings,
    "agent": AgentSettings,
    "voice": VoiceSettings,
    "evals": EvalsSettings,
    "pytest-pg": PgTestSettings,
}
TS_PACKAGES = {"gateway": "@orderbol/gateway", "web": "@orderbol/web"}
_COMPOSE_VAR = re.compile(r"(?<!\$)\$\{([A-Z_][A-Z0-9_]*)")


def parse_env_example(text: str) -> list[str]:
    keys = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        assert "=" in line, f"not KEY=VALUE: {line!r}"
        keys.append(line.split("=", 1)[0].strip())
    return keys


def compose_keys(text: str) -> set[str]:
    return set(_COMPOSE_VAR.findall(text))


def ts_keys(repo_root: Path, package: str) -> set[str]:
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        pytest.fail("pnpm not found: cannot read TypeScript env schemas")
    out = subprocess.run(
        [pnpm, "--silent", "--filter", package, "run", "env:keys"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    ).stdout
    return set(json.loads(out.strip().splitlines()[-1]))


def drift(
    example: list[str], consumers: dict[str, set[str]]
) -> tuple[dict[str, set[str]], set[str]]:
    """Return (keys each consumer reads that are missing from example, unused example keys)."""
    listed = set(example)
    missing = {name: keys - listed for name, keys in consumers.items() if keys - listed}
    used = set().union(*consumers.values())
    return missing, listed - used


@pytest.fixture(scope="module")
def consumers(repo_root: Path) -> dict[str, set[str]]:
    found = {name: env_var_names(cls) for name, cls in PY_SETTINGS.items()}
    for name, package in TS_PACKAGES.items():
        found[name] = ts_keys(repo_root, package)
    found["docker-compose"] = compose_keys(
        (repo_root / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    )
    return found


@pytest.fixture(scope="module")
def example(repo_root: Path) -> list[str]:
    return parse_env_example((repo_root / ".env.example").read_text(encoding="utf-8"))


def test_env_example_has_no_duplicate_keys(example: list[str]) -> None:
    dupes = sorted({k for k in example if example.count(k) > 1})
    assert dupes == []


def test_every_consumer_key_is_in_env_example(
    example: list[str], consumers: dict[str, set[str]]
) -> None:
    missing, _ = drift(example, consumers)
    assert missing == {}, f"add these keys to .env.example: {missing}"


def test_every_env_example_key_is_read_by_something(
    example: list[str], consumers: dict[str, set[str]]
) -> None:
    _, unused = drift(example, consumers)
    assert unused == set(), f"keys in .env.example that nothing reads: {sorted(unused)}"


def test_consumers_were_actually_read(consumers: dict[str, set[str]]) -> None:
    # Guards the guard: an empty consumer would make the drift test vacuous.
    assert all(consumers.values()), {k: v for k, v in consumers.items() if not v}
    assert "INTERNAL_TOKEN_GATEWAY" in consumers["gateway"]
    assert "DATABASE_URL" in consumers["core"]
    assert "POSTGRES_PASSWORD" in consumers["docker-compose"]


def test_drift_detects_a_removed_key(example: list[str], consumers: dict[str, set[str]]) -> None:
    for removed in ("DATABASE_URL", "INTERNAL_TOKEN_GATEWAY", "POSTGRES_HOST_PORT"):
        missing, _ = drift([k for k in example if k != removed], consumers)
        assert any(removed in keys for keys in missing.values()), removed


def test_drift_detects_an_unused_key(example: list[str], consumers: dict[str, set[str]]) -> None:
    _, unused = drift([*example, "SOMETHING_NOBODY_READS"], consumers)
    assert unused == {"SOMETHING_NOBODY_READS"}


def test_compose_parser_ignores_escaped_dollars() -> None:
    assert compose_keys('a: ${A:?x}\nb: "$${B}"\nc: ${C_1}') == {"A", "C_1"}
