"""Mcp service settings (the only settings module for this service)."""

from __future__ import annotations

from pydantic import SecretStr

from pycommon.settings import BaseServiceSettings, InternalToken

# Host headers the Streamable HTTP endpoint answers (DNS-rebinding protection).
LOCAL_HOSTS = "127.0.0.1:*,localhost:*,[::1]:*"


class Settings(BaseServiceSettings):
    # Core API base URL
    core_url: str = "http://localhost:8001"
    # This service's token when calling core
    internal_token_mcp: InternalToken

    # Callers accepted over Streamable HTTP, one token each. Not needed for stdio.
    internal_token_agent: InternalToken | None = None
    internal_token_voice: InternalToken | None = None

    # Comma-separated Host header values the HTTP endpoint accepts ("name:*" = any port).
    mcp_allowed_hosts: str = LOCAL_HOSTS

    def caller_tokens(self) -> dict[str, SecretStr | None]:
        return {"agent": self.internal_token_agent, "voice": self.internal_token_voice}

    def allowed_hosts(self) -> list[str]:
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]
