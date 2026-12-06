"""Core service settings (the only settings module for this service)."""

from __future__ import annotations

from pydantic import SecretStr

from pycommon.settings import BaseServiceSettings, InternalToken


class Settings(BaseServiceSettings):
    # postgresql://user:password@host:port/db  (driver suffix is added in code)
    database_url: str

    # Tokens core accepts, one per caller service (INTERNAL_TOKEN_<CALLER>).
    internal_token_gateway: InternalToken
    internal_token_mcp: InternalToken
    internal_token_agent: InternalToken
    internal_token_voice: InternalToken

    def caller_tokens(self) -> dict[str, SecretStr | None]:
        return {
            "gateway": self.internal_token_gateway,
            "mcp": self.internal_token_mcp,
            "agent": self.internal_token_agent,
            "voice": self.internal_token_voice,
        }
