import secrets

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from orderbol_voice.main import create_app
from orderbol_voice.settings import Settings


def test_healthz() -> None:
    settings = Settings(internal_token_voice=secrets.token_hex(24))
    with TestClient(create_app(settings)) as client:
        resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "service": "voice"}


def test_settings_require_internal_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INTERNAL_TOKEN_VOICE", raising=False)
    with pytest.raises(ValidationError):
        Settings()  # type: ignore[call-arg]
