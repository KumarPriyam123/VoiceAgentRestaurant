"""Settings base shared by every Python service.

Each service defines exactly one ``Settings`` class that subclasses
``BaseServiceSettings``. Values come from the process environment only:
``scripts/dev.sh`` exports ``.env`` before starting services, docker compose
passes ``env_file``, and tests build settings with explicit keyword arguments.

``env_var_names`` lists the environment variables a settings class reads. The
repository drift test compares that list against ``.env.example``.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AliasChoices, AliasPath, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["dev", "test", "prod"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

# Minimum length for shared secrets such as internal bearer tokens.
MIN_SECRET_LENGTH = 32

# A shared secret such as INTERNAL_TOKEN_<CALLER>; too-short values fail at startup.
InternalToken = Annotated[SecretStr, Field(min_length=MIN_SECRET_LENGTH)]


class BaseServiceSettings(BaseSettings):
    """Fields every service has. Subclasses add their own."""

    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=False,
        extra="ignore",
        frozen=True,
    )

    app_env: AppEnv = "dev"
    log_level: LogLevel = "INFO"
    # Where spans go (OTLP over HTTP, e.g. http://127.0.0.1:4318); empty: tracing is off
    otel_exporter_otlp_endpoint: str | None = None
    # Share of traces kept, decided once where the trace starts
    otel_traces_sampler_arg: Annotated[float, Field(ge=0, le=1)] = 1.0

    @field_validator("otel_exporter_otlp_endpoint", mode="before")
    @classmethod
    def _no_endpoint(cls, value: object) -> object:
        return None if value == "" else value


class LangfuseSettings(BaseServiceSettings):
    """For the services that talk to language models: they also report to Langfuse."""

    langfuse_base_url: str = "https://cloud.langfuse.com"
    langfuse_project_id: str | None = None
    langfuse_secret_key: SecretStr | None = None

    @field_validator("langfuse_project_id", "langfuse_secret_key", mode="before")
    @classmethod
    def _not_configured(cls, value: object) -> object:
        return None if value == "" else value

    @property
    def langfuse_on(self) -> bool:
        return self.langfuse_project_id is not None and self.langfuse_secret_key is not None


def env_var_names(settings_cls: type[BaseSettings]) -> set[str]:
    """Return the upper-cased environment variable names a settings class reads."""
    prefix = str(settings_cls.model_config.get("env_prefix", "") or "")
    names: set[str] = set()
    for field_name, field in settings_cls.model_fields.items():
        alias = field.validation_alias or field.alias
        if alias is None:
            names.add(f"{prefix}{field_name}".upper())
        elif isinstance(alias, str):
            names.add(alias.upper())
        elif isinstance(alias, AliasChoices):
            for choice in alias.choices:
                if isinstance(choice, str):
                    names.add(choice.upper())
        elif isinstance(alias, AliasPath):  # pragma: no cover - not used by our settings
            first = alias.path[0]
            if isinstance(first, str):
                names.add(first.upper())
    return names


def secret_value(secret: SecretStr | None) -> str:
    """Unwrap an optional secret; empty string when unset."""
    return "" if secret is None else secret.get_secret_value()
