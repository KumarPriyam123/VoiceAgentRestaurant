import secrets
from collections.abc import Callable

import pytest

from orderbol_core.settings import Settings

MakeSettings = Callable[[str], Settings]


@pytest.fixture(scope="session")
def tokens() -> dict[str, str]:
    return {name: secrets.token_hex(24) for name in ("gateway", "mcp", "agent", "voice")}


@pytest.fixture(scope="session")
def make_settings(tokens: dict[str, str]) -> MakeSettings:
    def _make(database_url: str) -> Settings:
        return Settings(
            database_url=database_url,
            internal_token_gateway=tokens["gateway"],
            internal_token_mcp=tokens["mcp"],
            internal_token_agent=tokens["agent"],
            internal_token_voice=tokens["voice"],
        )

    return _make


@pytest.fixture
def offline_settings(make_settings: MakeSettings) -> Settings:
    """Settings pointing at a closed port: for tests that must not touch a database."""
    return make_settings("postgresql://nobody:nothing@127.0.0.1:1/none")
