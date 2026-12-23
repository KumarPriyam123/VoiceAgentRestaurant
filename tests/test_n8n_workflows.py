"""Validation for exported n8n workflows (P11): structure, zero secrets, env references."""

import json
import re
from pathlib import Path

from tests.test_env_drift import compose_keys, parse_env_example

WORKFLOWS_DIR = Path(__file__).resolve().parents[1] / "n8n" / "workflows"
EXPECTED_FILES = {
    "order-status-notify.json",
    "daily-digest.json",
    "abandoned-cart-nudge.json",
    "error-alerts.json",
    "call-retention.json",
}
ENV_REF_RE = re.compile(r"\$env\.([A-Z][A-Z0-9_]*)")
FORBIDDEN_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"rzp_(?:live|test)_[A-Za-z0-9]{8,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"),
)


def _load_workflows() -> dict[str, dict[str, object]]:
    files = sorted(WORKFLOWS_DIR.glob("*.json"))
    return {f.name: json.loads(f.read_text(encoding="utf-8")) for f in files}


def test_expected_n8n_workflows_exist_and_have_unique_ids() -> None:
    workflows = _load_workflows()
    assert set(workflows) == EXPECTED_FILES
    ids = [str(wf["id"]) for wf in workflows.values()]
    assert len(ids) == len(set(ids))
    assert all(len(i) >= 8 for i in ids)


def test_workflows_contain_no_credentials_or_hardcoded_secrets() -> None:
    for name, wf in _load_workflows().items():
        raw = json.dumps(wf)
        for pattern in FORBIDDEN_SECRET_PATTERNS:
            assert not pattern.search(raw), f"possible secret in {name}"
        nodes = wf.get("nodes", [])
        assert isinstance(nodes, list)
        assert nodes
        for node in nodes:
            assert isinstance(node, dict)
            assert "credentials" not in node, f"hardcoded credentials block in {name}"


def test_workflow_env_refs_are_defined_in_env_example_and_compose(repo_root: Path) -> None:
    env_text = (repo_root / ".env.example").read_text(encoding="utf-8")
    env_example_keys = set(parse_env_example(env_text))
    compose_env_keys = compose_keys(
        (repo_root / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    )
    for name, wf in _load_workflows().items():
        refs = set(ENV_REF_RE.findall(json.dumps(wf)))
        assert refs, f"expected env refs in {name}"
        missing_env = refs - env_example_keys
        assert not missing_env, f"{name} missing from .env.example: {missing_env}"
        missing_compose = refs - compose_env_keys
        assert not missing_compose, f"{name} missing from compose: {missing_compose}"


def test_workflows_use_ist_timezone_and_wire_error_alerts() -> None:
    workflows = _load_workflows()
    error_id = workflows["error-alerts.json"]["id"]
    for name, wf in workflows.items():
        settings = wf.get("settings")
        assert isinstance(settings, dict)
        assert settings.get("timezone") == "Asia/Kolkata", name
        if name != "error-alerts.json":
            assert settings.get("errorWorkflow") == error_id, name


def test_scheduled_workflows_can_also_be_run_now() -> None:
    """``n8n execute`` and the editor's button need a manual trigger: a schedule-only
    workflow fails with "Missing node to start execution". Both triggers must start
    the same step, so a manual run proves what the schedule will do."""
    scheduled = 0
    for name, wf in _load_workflows().items():
        nodes = wf["nodes"]
        connections = wf["connections"]
        assert isinstance(nodes, list)
        assert isinstance(connections, dict)
        by_type = {n["type"]: n["name"] for n in nodes}
        schedule = by_type.get("n8n-nodes-base.scheduleTrigger")
        if schedule is None:
            continue
        scheduled += 1
        manual = by_type.get("n8n-nodes-base.manualTrigger")
        assert manual is not None, name
        assert connections[manual] == connections[schedule], name
    assert scheduled == 3
