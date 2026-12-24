"""Voice service settings (the only settings module for this service)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator

from pycommon.settings import InternalToken, LangfuseSettings


class Settings(LangfuseSettings):
    # Agent service base URL
    agent_url: str = "http://localhost:8003"
    # Core API base URL
    core_url: str = "http://localhost:8001"
    # MCP server base URL (pipeline B runs the model's tools itself)
    mcp_url: str = "http://localhost:8002"
    # This service's token for internal calls
    internal_token_voice: InternalToken
    # Gateway token accepted on GET /internal/recordings/{call_id}/{track} (P10)
    internal_token_gateway: InternalToken | None = None
    # n8n token accepted on POST /internal/retention (P11)
    internal_token_n8n: InternalToken | None = None

    # Speech-to-text engine for pipeline A (P02 default: elevenlabs)
    # "local" is the project's own model (P08), in VOICE_MODEL_DIR/whisper-small-hinglish
    voice_stt: Literal["elevenlabs", "sarvam", "local"] = "elevenlabs"
    # Text-to-speech engine and voice
    voice_tts: Literal["sarvam"] = "sarvam"
    voice_tts_speaker: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,64}$")] = "shubh_enhi_ads"
    sarvam_api_key: SecretStr | None = None
    elevenlabs_api_key: SecretStr | None = None
    # Guest audio goes to ElevenLabs only after training use is switched off there
    elevenlabs_training_opt_out: bool = False

    # Pipeline B: OpenAI realtime voice. The key stays in this service.
    openai_api_key: SecretStr | None = None
    realtime_model: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")] = "gpt-realtime-2.1"
    realtime_voice: Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,64}$")] = "marin"
    realtime_effort: Literal["minimal", "low", "medium", "high", "xhigh"] = "low"
    realtime_transcribe_model: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")] = (
        "gpt-transcribe"
    )

    # Recordings (gitignored) and the VAD model, relative to the repo root
    voice_recordings_dir: str = "data/recordings"
    # Finished recordings move to this S3 bucket (P13); unset: they stay in the folder
    recordings_bucket: str | None = None
    # SQS queue for the work after a call (P13); unset: it runs in this process
    post_call_queue_url: str | None = None
    voice_model_dir: str = "data/models"
    retention_days: Annotated[int, Field(ge=1, le=365)] = 30

    # Endpointing: speech probability threshold, shortest speech, silence that ends a turn
    vad_threshold: Annotated[float, Field(gt=0, lt=1)] = 0.5
    vad_min_speech_ms: Annotated[int, Field(ge=64, le=2000)] = 200
    vad_silence_ms: Annotated[int, Field(ge=200, le=3000)] = 700

    # Limits per call and per process
    call_max_seconds: Annotated[int, Field(ge=30, le=3600)] = 480
    call_idle_seconds: Annotated[int, Field(ge=10, le=600)] = 60
    voice_max_sessions: Annotated[int, Field(ge=1, le=500)] = 20
    # Public demo (P14): a call needs a pass from an invite code and is at most
    # DEMO_CALL_S long
    demo_mode: bool = False
    # Phone line (P15): what the provider signs in with, wss://<key>:<token>@…/ws/phone.
    # Without both, nobody can call.
    phone_stream_key: InternalToken | None = None
    phone_stream_token: InternalToken | None = None
    # While the demo is public, phone calls count against this invite and its budget
    phone_invite_code: SecretStr | None = None
    # Browser origins allowed to open a call (comma-separated)
    voice_allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    @field_validator(
        "sarvam_api_key",
        "elevenlabs_api_key",
        "openai_api_key",
        "internal_token_gateway",
        "internal_token_n8n",
        "recordings_bucket",
        "post_call_queue_url",
        "phone_stream_key",
        "phone_stream_token",
        "phone_invite_code",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if value == "" else value

    @property
    def origins(self) -> frozenset[str]:
        return frozenset(o.strip() for o in self.voice_allowed_origins.split(",") if o.strip())
