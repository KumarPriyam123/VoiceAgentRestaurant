from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from pycommon.auth import InternalAuth

MCP = "m" * 40
AGENT = "a" * 40


def _client() -> TestClient:
    auth = InternalAuth({"mcp": SecretStr(MCP), "agent": SecretStr(AGENT), "voice": None})
    app = FastAPI()

    @app.get("/only-mcp")
    async def only_mcp(caller: Annotated[str, Depends(auth.require("mcp"))]) -> dict[str, str]:
        return {"caller": caller}

    return TestClient(app)


def test_missing_token_is_401() -> None:
    resp = _client().get("/only-mcp")
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "header",
    [f"Bearer {'x' * 40}", f"Basic {MCP}", MCP, "Bearer ", f"Bearer {MCP}extra"],
)
def test_unknown_or_malformed_token_is_401(header: str) -> None:
    assert _client().get("/only-mcp", headers={"Authorization": header}).status_code == 401


def test_known_caller_not_allowed_is_403() -> None:
    resp = _client().get("/only-mcp", headers={"Authorization": f"Bearer {AGENT}"})
    assert resp.status_code == 403


def test_allowed_caller_passes() -> None:
    resp = _client().get("/only-mcp", headers={"Authorization": f"bearer {MCP}"})
    assert resp.status_code == 200
    assert resp.json() == {"caller": "mcp"}


def test_short_token_rejected_at_startup() -> None:
    with pytest.raises(ValueError, match="at least"):
        InternalAuth({"mcp": SecretStr("short")})


def test_shared_token_rejected_at_startup() -> None:
    with pytest.raises(ValueError, match="share"):
        InternalAuth({"mcp": SecretStr(MCP), "agent": SecretStr(MCP)})


def test_route_cannot_allow_unconfigured_caller() -> None:
    auth = InternalAuth({"mcp": SecretStr(MCP), "voice": None})
    with pytest.raises(ValueError, match="voice"):
        auth.require("voice")
