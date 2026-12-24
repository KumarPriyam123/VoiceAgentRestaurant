"""Core service settings (the only settings module for this service)."""

from __future__ import annotations

import time
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator

from orderbol_core.domain.confirmation import Clock, ConfirmationSigner, parse_keys
from orderbol_core.domain.phone import PhoneCipher
from orderbol_core.store.demo import DemoLimits
from orderbol_core.store.ops import AlertLimits
from pycommon.settings import BaseServiceSettings, InternalToken, secret_value


class SearchSettings(BaseServiceSettings):
    """What menu search maintenance needs (scripts/search.sh): no service secrets."""

    # postgresql://user:password@host:port/db  (driver suffix is added in code)
    database_url: str

    # The restaurant this deployment serves (seeded by `python -m orderbol_core.seed`).
    restaurant_slug: str = "chulha-and-co"

    # Menu search embeddings (P03): "local" runs multilingual-e5-small from
    # EMBEDDING_MODEL_DIR (scripts/search.sh models); "openai" calls the OpenAI API
    # with OPENAI_API_KEY; "none" turns vector ranking off (lexical search only).
    embedding_provider: Literal["local", "openai", "none"] = "local"
    # Relative paths are from the working directory (the repo root in dev).
    embedding_model_dir: Path = Path("data/models")
    openai_api_key: SecretStr | None = None

    @field_validator("openai_api_key", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if value == "" else value


class Settings(SearchSettings):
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

    # Calls and transcripts older than this are deleted (I7, DPDP); the voice
    # service deletes recording files on the same schedule.
    retention_days: Annotated[int, Field(ge=1, le=365)] = 30

    # Guest phone hashing + encryption at rest (P09, I7). Optional in Settings so
    # earlier-phase unit tests that do not touch contacts stay self-contained; dev
    # and prod populate both via .env.example.
    phone_hash_secret: InternalToken | None = None
    phone_encryption_key: InternalToken | None = None

    # Outbox relay (P09): core -> Redis pub/sub + gateway /internal/events.
    redis_url: str = "redis://127.0.0.1:46379/0"
    gateway_url: str = "http://127.0.0.1:4000"
    internal_token_core: InternalToken | None = None
    outbox_relay_enabled: bool = False
    outbox_poll_ms: Annotated[int, Field(ge=100, le=60_000)] = 500

    # n8n automations (P11): dedicated caller token + HMAC-signed order-status webhook.
    internal_token_n8n: InternalToken | None = None
    n8n_webhook_secret: InternalToken | None = None
    n8n_order_status_webhook_url: str | None = None

    # Alerts to the owner (P12): share of failed calls, how long guests wait for an answer
    # (p95), both over the last ALERT_WINDOW_MINUTES, and the day's estimated spend.
    alert_window_minutes: Annotated[int, Field(ge=15, le=1440)] = 60
    alert_error_rate: Annotated[float, Field(ge=0, le=1)] = 0.2
    alert_voice_p95_ms: Annotated[int, Field(ge=100, le=60_000)] = 3000
    alert_daily_spend_paise: Annotated[int, Field(ge=0)] = 20_000
    # Public demo (P14): no new call once today's calls cost this much, and what a call
    # counts for until its cost is known
    demo_daily_spend_paise: Annotated[int, Field(ge=0)] = 30_000
    demo_call_reserve_paise: Annotated[int, Field(ge=0)] = 2_500

    @field_validator(
        "phone_hash_secret",
        "phone_encryption_key",
        "internal_token_core",
        "internal_token_n8n",
        "n8n_webhook_secret",
        "n8n_order_status_webhook_url",
        mode="before",
    )
    @classmethod
    def _empty_secret_is_unset(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def _check_confirm_keys(self) -> Settings:
        # Fail at startup, not on the first read-back.
        self.confirmation_signer()
        return self

    def phone_cipher(self) -> PhoneCipher | None:
        if self.phone_hash_secret is None or self.phone_encryption_key is None:
            return None
        return PhoneCipher(
            hash_secret=secret_value(self.phone_hash_secret),
            encryption_key=secret_value(self.phone_encryption_key),
        )

    def demo_limits(self) -> DemoLimits:
        return DemoLimits(self.demo_daily_spend_paise, self.demo_call_reserve_paise)

    def alert_limits(self) -> AlertLimits:
        return AlertLimits(
            window=timedelta(minutes=self.alert_window_minutes),
            error_rate=self.alert_error_rate,
            voice_p95_ms=self.alert_voice_p95_ms,
            daily_spend_paise=self.alert_daily_spend_paise,
        )

    def caller_tokens(self) -> dict[str, SecretStr | None]:
        return {
            "gateway": self.internal_token_gateway,
            "mcp": self.internal_token_mcp,
            "agent": self.internal_token_agent,
            "voice": self.internal_token_voice,
            "n8n": self.internal_token_n8n,
        }

    def confirmation_signer(self, clock: Clock = time.time) -> ConfirmationSigner:
        return ConfirmationSigner(
            parse_keys(self.confirm_token_keys.get_secret_value()),
            self.confirm_token_active_kid,
            self.confirm_token_ttl_seconds,
            clock,
        )
