"""Mcp service settings (the only settings module for this service)."""

from __future__ import annotations

from pycommon.settings import BaseServiceSettings, InternalToken


class Settings(BaseServiceSettings):
    # Core API base URL
    core_url: str = "http://localhost:8001"
    # This service's token when calling core
    internal_token_mcp: InternalToken
