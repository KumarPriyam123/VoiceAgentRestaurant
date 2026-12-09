"""Agent service settings (the only settings module for this service).

Model names and effort levels are settings, not code: they come from each
provider's current model list (see docs/DECISIONS.md for the doc links).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr, field_validator

from pycommon.settings import BaseServiceSettings, InternalToken

LLMProvider = Literal["openai", "anthropic"]
Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]


class Settings(BaseServiceSettings):
    # MCP server base URL (the Streamable HTTP endpoint is <MCP_URL>/mcp)
    mcp_url: str = "http://localhost:8002"
    # Core API base URL
    core_url: str = "http://localhost:8001"
    # This service's token for internal calls (to MCP)
    internal_token_agent: InternalToken
    # Callers the agent's own API accepts
    internal_token_gateway: InternalToken | None = None
    internal_token_voice: InternalToken | None = None

    # Conversation checkpoints (LangGraph) live in this database, in their own schema.
    database_url: str | None = None
    agent_checkpoint_schema: str = Field("langgraph", pattern=r"^[a-z_][a-z0-9_]{0,62}$")
    # Messages of history the models see (the cart itself is always given in full).
    agent_history_messages: int = Field(16, ge=2, le=100)

    agent_llm_provider: LLMProvider = "openai"
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    # "large" runs the order and menu-question agents; "small" routes and reads replies
    # to the read-back.
    openai_model_large: str = "gpt-6.2-sol"
    openai_model_small: str = "gpt-6-luna"
    openai_effort_large: Effort = "low"
    openai_effort_small: Effort = "none"
    anthropic_model_large: str = "claude-sonnet-5-5"
    anthropic_model_small: str = "claude-haiku-5-5"
    anthropic_effort_large: Effort = "low"
    anthropic_effort_small: Effort = "low"

    @field_validator("openai_api_key", "anthropic_api_key", "database_url", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if value == "" else value
