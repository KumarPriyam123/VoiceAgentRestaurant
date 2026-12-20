"""Eval settings (the only settings module for the evals package).

API keys are optional: unit tests never need them, and a live run that needs a
missing key fails with a message naming it.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr, field_validator

from orderbol_evals.asr.paths import DEFAULT_DATA_DIR, REPO_ROOT
from pycommon.settings import BaseServiceSettings

DEFAULT_MODELS_DIR = REPO_ROOT / "data" / "models"


class Settings(BaseServiceSettings):
    # OpenAI API key for the transcription configurations (paid)
    openai_api_key: SecretStr | None = None
    # Sarvam API key for speech-to-text and the synthetic (TTS) set (paid)
    sarvam_api_key: SecretStr | None = None
    # ElevenLabs API key for Scribe speech-to-text (free plan has a monthly allowance)
    elevenlabs_api_key: SecretStr | None = None
    # true only after switching off "Improve the models for everyone" in the
    # ElevenLabs account; real recordings are not sent to ElevenLabs otherwise
    elevenlabs_training_opt_out: bool = False
    # Deepgram API key for Nova-3 speech-to-text (one-time free credit)
    deepgram_api_key: SecretStr | None = None
    # Groq API key for hosted Whisper (free tier, rate limited)
    groq_api_key: SecretStr | None = None
    # Audio, consent records and model weights; relative paths are from the repo root
    asr_data_dir: Path = DEFAULT_DATA_DIR
    # The menu search suite runs in its own database next to this one: same
    # server, name + "_eval" (dropped and recreated on every run; local only).
    database_url: str | None = None
    # Menu search embedding weights (shared with core); relative to the repo root
    embedding_model_dir: Path = DEFAULT_MODELS_DIR
    # The voice comparison reads scripted calls from core's call log
    core_url: str = "http://127.0.0.1:8001"
    internal_token_voice: SecretStr | None = None

    @field_validator(
        "openai_api_key",
        "sarvam_api_key",
        "elevenlabs_api_key",
        "deepgram_api_key",
        "groq_api_key",
        "internal_token_voice",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("elevenlabs_training_opt_out", mode="before")
    @classmethod
    def _empty_is_false(cls, value: object) -> object:
        return False if value == "" else value

    @field_validator("database_url", mode="before")
    @classmethod
    def _empty_url_is_unset(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("asr_data_dir", "embedding_model_dir", mode="after")
    @classmethod
    def _from_repo_root(cls, value: Path) -> Path:
        return value if value.is_absolute() else REPO_ROOT / value
