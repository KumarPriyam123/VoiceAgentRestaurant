from pydantic import AliasChoices, Field
from pydantic_settings import SettingsConfigDict

from pycommon.settings import BaseServiceSettings, env_var_names


class _Prefixed(BaseServiceSettings):
    model_config = SettingsConfigDict(env_prefix="svc_")
    port: int = 1


class _Aliased(BaseServiceSettings):
    url: str = Field(default="x", validation_alias="CORE_URL")
    either: str = Field(default="y", validation_alias=AliasChoices("ONE", "TWO"))


def test_env_var_names_plain() -> None:
    assert env_var_names(BaseServiceSettings) == {"APP_ENV", "LOG_LEVEL"}


def test_env_var_names_prefix() -> None:
    assert env_var_names(_Prefixed) == {"SVC_APP_ENV", "SVC_LOG_LEVEL", "SVC_PORT"}


def test_env_var_names_aliases() -> None:
    assert env_var_names(_Aliased) == {"APP_ENV", "LOG_LEVEL", "CORE_URL", "ONE", "TWO"}
