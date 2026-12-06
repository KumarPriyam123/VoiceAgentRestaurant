import pytest
from fastapi.testclient import TestClient

from orderbol_core.db import async_dsn
from orderbol_core.main import create_app
from orderbol_core.settings import Settings


def test_healthz(offline_settings: Settings) -> None:
    with TestClient(create_app(offline_settings)) as client:
        resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "service": "core"}


def test_readyz_503_when_db_unreachable(offline_settings: Settings) -> None:
    with TestClient(create_app(offline_settings)) as client:
        resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["checks"]["postgres"].startswith("error")


@pytest.mark.parametrize("caller", ["gateway", "mcp", "agent", "voice"])
def test_whoami_identifies_each_caller(
    offline_settings: Settings, tokens: dict[str, str], caller: str
) -> None:
    with TestClient(create_app(offline_settings)) as client:
        resp = client.get("/internal/whoami", headers={"Authorization": f"Bearer {tokens[caller]}"})
    assert resp.status_code == 200
    assert resp.json() == {"caller": caller}


def test_whoami_rejects_unknown_caller(offline_settings: Settings) -> None:
    with TestClient(create_app(offline_settings)) as client:
        resp = client.get("/internal/whoami", headers={"Authorization": "Bearer " + "z" * 48})
    assert resp.status_code == 401


@pytest.mark.parametrize(
    ("dsn", "expected"),
    [
        ("postgresql://u:p@localhost:5432/db", "postgresql+asyncpg://u:p@localhost:5432/db"),
        ("postgresql+psycopg://u:p@h/db", "postgresql+asyncpg://u:p@h/db"),
    ],
)
def test_async_dsn(dsn: str, expected: str) -> None:
    assert async_dsn(dsn) == expected


def test_async_dsn_rejects_other_backends() -> None:
    with pytest.raises(ValueError, match="postgresql"):
        async_dsn("sqlite:///x.db")
