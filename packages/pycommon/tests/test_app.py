import json

import pytest
from fastapi.testclient import TestClient

from pycommon.app import create_base_app
from pycommon.settings import BaseServiceSettings


def _app(**kwargs: object) -> TestClient:
    return TestClient(create_base_app(service="demo", settings=BaseServiceSettings(), **kwargs))  # type: ignore[arg-type]


def test_healthz_ok() -> None:
    resp = _app().get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "service": "demo"}


def test_request_id_generated_and_returned() -> None:
    resp = _app().get("/healthz")
    assert len(resp.headers["x-request-id"]) == 32


def test_safe_request_id_is_propagated() -> None:
    resp = _app().get("/healthz", headers={"X-Request-ID": "abc-123"})
    assert resp.headers["x-request-id"] == "abc-123"


def test_unsafe_request_id_is_replaced() -> None:
    resp = _app().get("/healthz", headers={"X-Request-ID": "bad id <script>"})
    assert resp.headers["x-request-id"] != "bad id <script>"
    assert len(resp.headers["x-request-id"]) == 32


def test_access_log_is_json_with_request_id(capsys: pytest.CaptureFixture[str]) -> None:
    _app().get("/healthz", headers={"X-Request-ID": "trace-me"})
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    access = [x for x in lines if x["logger"] == "orderbol.access"]
    assert access, lines
    assert access[-1]["request_id"] == "trace-me"
    assert access[-1]["status"] == 200
    assert access[-1]["path"] == "/healthz"


async def _ok() -> None:
    return None


async def _boom() -> None:
    raise ConnectionError("db down")


def test_readyz_ok_when_checks_pass() -> None:
    resp = _app(readiness_checks={"db": _ok}).get("/readyz")
    assert resp.status_code == 200
    assert resp.json()["checks"] == {"db": "ok"}


def test_readyz_503_when_a_check_fails() -> None:
    resp = _app(readiness_checks={"db": _ok, "redis": _boom}).get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["checks"] == {"db": "ok", "redis": "error: ConnectionError"}
