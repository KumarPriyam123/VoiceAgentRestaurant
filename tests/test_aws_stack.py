"""scripts/lib/aws_stack.py against moto's in-memory AWS, and infra/aws/services.json (P13)."""

import importlib.util
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from moto import mock_aws

ROOT = Path(__file__).resolve().parents[1]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("aws_stack", ROOT / "scripts/lib/aws_stack.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["aws_stack"] = module
    spec.loader.exec_module(module)
    return module


stack: Any = _load()


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        yield


def _example_keys() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, re.M))


def test_every_secret_of_a_service_is_a_key_someone_can_look_up() -> None:
    named = {key for s in stack.SERVICES.values() for key in s["secrets"]}
    assert named - _example_keys() == {"DB_POSTGRESDB_PASSWORD"}  # N8N_DB_PASSWORD in .env


def test_secrets_are_complete_shared_and_not_the_ones_of_this_machine() -> None:
    env = {key: f"local-{key}" for key in _example_keys()}
    made = stack.build_secrets(env, {}, "db.example")
    for name, service in stack.SERVICES.items():
        assert list(made.get(name, {})) == service["secrets"]
    # Provider keys are the owner's; everything of our own is new for this stack.
    assert made["voice"]["SARVAM_API_KEY"] == "local-SARVAM_API_KEY"
    ours = {*stack.GENERATED, "DATABASE_URL", "CONFIRM_TOKEN_KEYS", "CONFIRM_TOKEN_ACTIVE_KID"}
    for values in made.values():
        for key, value in values.items():
            assert (key in ours) != value.startswith("local-"), key
    assert made["core"]["INTERNAL_TOKEN_VOICE"] == made["voice"]["INTERNAL_TOKEN_VOICE"]
    assert made["core"]["DATABASE_URL"] == made["agent"]["DATABASE_URL"]
    assert "@db.example:5432/orderbol" in made["core"]["DATABASE_URL"]


def test_a_second_run_keeps_our_secrets_and_takes_new_provider_keys() -> None:
    first = stack.build_secrets({"OPENAI_API_KEY": ""}, {}, "db.example")
    assert first["agent"]["OPENAI_API_KEY"] == ""
    second = stack.build_secrets({"OPENAI_API_KEY": "key"}, first, "db.example")
    assert second["agent"]["OPENAI_API_KEY"] == "key"
    assert second["core"] == first["core"]
    assert second["n8n"] == first["n8n"]


def test_a_secret_without_a_value_yet_is_not_an_error(aws: None) -> None:
    manager = stack.client("secretsmanager")
    names = [name for name, s in stack.SERVICES.items() if s["secrets"]]
    with pytest.raises(stack.StackError, match="aws-setup"):
        stack.current_secrets(manager)
    for name in names:
        manager.create_secret(Name=f"orderbol/{name}")
    assert stack.current_secrets(manager) == {}
    manager.put_secret_value(SecretId="orderbol/mcp", SecretString=json.dumps({"A": "b"}))
    assert stack.current_secrets(manager) == {"mcp": {"A": "b"}}


def test_the_state_bucket_is_private_and_keeps_old_versions(aws: None) -> None:
    s3 = stack.client("s3")
    for _ in range(2):  # the second run finds it there
        stack.make_state_bucket(s3, "orderbol-terraform-1")
    blocked = s3.get_public_access_block(Bucket="orderbol-terraform-1")
    assert all(blocked["PublicAccessBlockConfiguration"].values())
    assert s3.get_bucket_versioning(Bucket="orderbol-terraform-1")["Status"] == "Enabled"


def _push(ecr: Any, image: str, tag: str) -> str:
    digest = "sha256:" + tag[0] * 64
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
            "config": {"mediaType": "x", "size": 1, "digest": digest},
            "layers": [{"mediaType": "x", "size": 1, "digest": digest}],
        }
    )
    ecr.put_image(repositoryName=f"orderbol/{image}", imageManifest=manifest, imageTag=tag)
    return manifest


def _live(ecr: Any, image: str) -> str | None:
    got = ecr.batch_get_image(repositoryName=f"orderbol/{image}", imageIds=[{"imageTag": "live"}])
    return got["images"][0]["imageManifest"] if got["images"] else None


@pytest.fixture
def registry(aws: None, monkeypatch: pytest.MonkeyPatch) -> Any:
    ecr = stack.client("ecr")
    for image in stack.BUILT:
        ecr.create_repository(repositoryName=f"orderbol/{image}")
    monkeypatch.setattr(stack, "database", lambda: {"DBInstanceStatus": "available"})
    return ecr


def test_a_failed_migration_puts_nothing_live(
    registry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails() -> None:
        raise stack.StackError("the migration failed")

    old = {image: _push(registry, image, "aaaa") for image in stack.BUILT}
    monkeypatch.setattr(stack, "migrate", lambda: None)
    monkeypatch.setattr(stack, "wait_until_stable", lambda names: None)
    monkeypatch.setattr(stack, "running_services", lambda: [])
    stack.release("aaaa")
    assert {image: _live(registry, image) for image in stack.BUILT} == old

    monkeypatch.setattr(stack, "running_services", lambda: ["core", "gateway"])
    monkeypatch.setattr(stack, "migrate", fails)
    for image in stack.BUILT:
        _push(registry, image, "bbbb")
    with pytest.raises(stack.StackError, match="migration failed"):
        stack.release("bbbb")
    assert {image: _live(registry, image) for image in stack.BUILT} == old


def test_a_commit_without_an_image_is_refused(
    registry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stack, "running_services", lambda: [])
    with pytest.raises(stack.StackError, match="has no image cccc"):
        stack.release("cccc")


def test_the_cost_of_an_hour_and_of_a_paused_month() -> None:
    # By hand: 3.25 vCPU x 0.02383 + 6.5 GB x 0.00261 + 0.0239 + 9 x 0.005 + 0.021
    assert stack.running_cost() == pytest.approx(0.18431, abs=1e-5)
    # 20 x 0.131 + 7 x 0.40 + 2 x 0.50 + 3 x 0.10
    assert sum(usd for _, usd in stack.left_when_down(20)) == pytest.approx(6.72)


def test_nothing_is_started_without_a_yes(aws: None, monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[str] = []
    monkeypatch.setattr(stack, "database", lambda: {"DBInstanceStatus": "stopped"})
    monkeypatch.setattr("builtins.input", lambda question: done.append(question) or "y")
    for step in ("start_database", "migrate", "terraform"):
        monkeypatch.setattr(stack, step, lambda *args, step=step: done.append(step))
    with pytest.raises(stack.StackError, match="nothing was changed"):
        stack.up()
    assert len(done) == 1
    assert "$0.18 an hour" in done[0]


def test_a_public_stack_needs_its_own_bot_check() -> None:
    for site, secret in (("", "x"), ("1x00000000000000000000AA", "0x4AAAsecret"), ("0x4AAA", "")):
        with pytest.raises(stack.StackError, match="TURNSTILE"):
            stack.check_turnstile({"TURNSTILE_SITE_KEY": site, "TURNSTILE_SECRET_KEY": secret})
    stack.check_turnstile({"TURNSTILE_SITE_KEY": "0x4AAA", "TURNSTILE_SECRET_KEY": "0x4AAAsecret"})
    with pytest.raises(stack.StackError, match="TURNSTILE"):  # what .env.example starts with
        stack.check_turnstile(stack.read_env(stack.ROOT / ".env.example"))


def test_the_web_app_is_told_that_the_demo_is_public() -> None:
    made = stack.build_secrets({}, {}, "db.example")
    web = stack.web_settings(made["gateway"], {"TURNSTILE_SITE_KEY": "0x4"}, "api.example", "14")
    assert (web["DEMO_MODE"], web["TURNSTILE_SITE_KEY"]) == ("true", "0x4")
    assert (web["PUBLIC_GATEWAY_URL"], web["RETENTION_DAYS"]) == ("https://api.example", "14")
    assert set(web) <= _example_keys()
