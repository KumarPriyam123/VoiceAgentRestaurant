"""Agent service settings (the only settings module for this service)."""

from __future__ import annotations

from pycommon.settings import BaseServiceSettings, InternalToken


class Settings(BaseServiceSettings):
    # MCP server base URL
    mcp_url: str = "http://localhost:8002"
    # Core API base URL
    core_url: str = "http://localhost:8001"
    # This service's token for internal calls
    internal_token_agent: InternalToken
