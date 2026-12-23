from pydantic import AliasChoices, Field
from pydantic_settings import SettingsConfigDict

from pycommon.settings import BaseServiceSettings, env_var_names


class _Prefixed(BaseServiceSettings):
    model_config = SettingsConfigDict(env_prefix="svc_")
    port: int = 1


class _Aliased(BaseServiceSettings):
    url: str = Field(default="x", validation_alias="CORE_URL")
    either: str = Field(default="y", validation_alias=AliasChoices("ONE", "TWO"))


BASE = {"APP_ENV", "LOG_LEVEL", "OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_TRACES_SAMPLER_ARG"}


def test_env_var_names_plain() -> None:
    assert env_var_names(BaseServiceSettings) == BASE


def test_env_var_names_prefix() -> None:
    assert env_var_names(_Prefixed) == {f"SVC_{k}" for k in BASE} | {"SVC_PORT"}


def test_env_var_names_aliases() -> None:
    assert env_var_names(_Aliased) == BASE | {"CORE_URL", "ONE", "TWO"}
