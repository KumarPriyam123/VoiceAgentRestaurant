"""Core service settings (the only settings module for this service)."""

from __future__ import annotations

import time
from typing import Annotated

from pydantic import Field, SecretStr, model_validator

from orderbol_core.domain.confirmation import Clock, ConfirmationSigner, parse_keys
from pycommon.settings import BaseServiceSettings, InternalToken


class Settings(BaseServiceSettings):
    # postgresql://user:password@host:port/db  (driver suffix is added in code)
    database_url: str

    # Tokens core accepts, one per caller service (INTERNAL_TOKEN_<CALLER>).
    internal_token_gateway: InternalToken
    internal_token_mcp: InternalToken
    internal_token_agent: InternalToken
    internal_token_voice: InternalToken

    # Read-back confirmation tokens. CONFIRM_TOKEN_KEYS is "kid:secret,kid:secret";
    # new tokens are signed with the active kid, the others still verify (rotation).
    confirm_token_keys: SecretStr
    confirm_token_active_kid: str
    confirm_token_ttl_seconds: Annotated[int, Field(ge=30, le=3600)] = 300

    # The restaurant this deployment serves (seeded by `python -m orderbol_core.seed`).
    restaurant_slug: str = "chulha-and-co"

    @model_validator(mode="after")
    def _check_confirm_keys(self) -> Settings:
        # Fail at startup, not on the first read-back.
        self.confirmation_signer()
        return self

    def caller_tokens(self) -> dict[str, SecretStr | None]:
        return {
            "gateway": self.internal_token_gateway,
            "mcp": self.internal_token_mcp,
            "agent": self.internal_token_agent,
            "voice": self.internal_token_voice,
        }

    def confirmation_signer(self, clock: Clock = time.time) -> ConfirmationSigner:
        return ConfirmationSigner(
            parse_keys(self.confirm_token_keys.get_secret_value()),
            self.confirm_token_active_kid,
            self.confirm_token_ttl_seconds,
            clock,
        )
