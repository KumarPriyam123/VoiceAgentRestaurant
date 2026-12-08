"""Engine construction from ``engines.yaml`` entries."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from pydantic import SecretStr

from orderbol_evals.asr.config import (
    DeepgramConfig,
    ElevenLabsConfig,
    EngineConfig,
    FasterWhisperConfig,
    GroqConfig,
    OpenAIConfig,
    SarvamConfig,
)
from orderbol_evals.asr.engines.base import Clip, EngineError, SttEngine
from orderbol_evals.asr.engines.local import FasterWhisperEngine
from orderbol_evals.asr.engines.remote import (
    DeepgramEngine,
    ElevenLabsEngine,
    GroqEngine,
    OpenAIEngine,
    SarvamEngine,
    deepgram_menu_words,
)
from orderbol_evals.asr.vocab import Vocabulary
from orderbol_evals.settings import Settings

__all__ = [
    "Clip",
    "EngineError",
    "SttEngine",
    "build_engine",
    "data_use_problems",
    "missing_keys",
]


def build_engine(
    cfg: EngineConfig, settings: Settings, vocab: Vocabulary, models_root: Path
) -> SttEngine:
    menu = [item.roman for item in vocab.items]
    if isinstance(cfg, FasterWhisperConfig):
        return FasterWhisperEngine(cfg, models_root)
    if isinstance(cfg, OpenAIConfig):
        return OpenAIEngine(cfg, settings.openai_api_key, keywords=menu)
    if isinstance(cfg, SarvamConfig):
        return SarvamEngine(cfg, settings.sarvam_api_key)
    if isinstance(cfg, ElevenLabsConfig):
        return ElevenLabsEngine(cfg, settings.elevenlabs_api_key, keyterms=menu)
    if isinstance(cfg, DeepgramConfig):
        words = deepgram_menu_words(menu, cfg.keyterm_skip)
        return DeepgramEngine(cfg, settings.deepgram_api_key, keyterms=words)
    if isinstance(cfg, GroqConfig):
        return GroqEngine(cfg, settings.groq_api_key)
    raise TypeError(f"unknown engine config {type(cfg).__name__}")  # pragma: no cover


def _key_for(cfg: EngineConfig, settings: Settings) -> tuple[str, SecretStr | None] | None:
    if isinstance(cfg, OpenAIConfig):
        return "OPENAI_API_KEY", settings.openai_api_key
    if isinstance(cfg, SarvamConfig):
        return "SARVAM_API_KEY", settings.sarvam_api_key
    if isinstance(cfg, ElevenLabsConfig):
        return "ELEVENLABS_API_KEY", settings.elevenlabs_api_key
    if isinstance(cfg, DeepgramConfig):
        return "DEEPGRAM_API_KEY", settings.deepgram_api_key
    if isinstance(cfg, GroqConfig):
        return "GROQ_API_KEY", settings.groq_api_key
    return None


def missing_keys(configs: list[EngineConfig], settings: Settings) -> list[str]:
    """Environment variables the chosen API engines need but are unset."""
    missing = set()
    for cfg in configs:
        needed = _key_for(cfg, settings)
        if needed is not None and needed[1] is None:
            missing.add(needed[0])
    return sorted(missing)


def data_use_problems(
    configs: list[EngineConfig], sources: Iterable[str], settings: Settings
) -> list[str]:
    """Reasons real recordings may not go to a chosen engine (speaker consent).

    ElevenLabs trains on audio from non-enterprise accounts unless the account
    owner switches it off; the API has no per-request opt-out. The run refuses
    to send real speakers' audio there until .env says it is switched off.
    Synthetic clips hold no personal data and are always allowed.
    """
    if "real" not in set(sources) or settings.elevenlabs_training_opt_out:
        return []
    names = [c.id for c in configs if isinstance(c, ElevenLabsConfig)]
    if not names:
        return []
    return [
        f"{', '.join(names)}: ElevenLabs uses audio to train its models unless the account "
        "owner switches it off. Turn off 'Improve the models for everyone' "
        "(elevenlabs.io > profile picture, top right > Terms and privacy > Data use), then set "
        "ELEVENLABS_TRAINING_OPT_OUT=true in .env; or use --source synthetic"
    ]
