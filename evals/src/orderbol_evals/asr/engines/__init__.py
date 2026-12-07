"""Engine construction from ``engines.yaml`` entries."""

from __future__ import annotations

from pathlib import Path

from orderbol_evals.asr.config import EngineConfig, FasterWhisperConfig, OpenAIConfig, SarvamConfig
from orderbol_evals.asr.engines.base import Clip, EngineError, SttEngine
from orderbol_evals.asr.engines.local import FasterWhisperEngine
from orderbol_evals.asr.engines.remote import OpenAIEngine, SarvamEngine
from orderbol_evals.asr.vocab import Vocabulary
from orderbol_evals.settings import Settings

__all__ = ["Clip", "EngineError", "SttEngine", "build_engine", "missing_keys"]


def build_engine(
    cfg: EngineConfig, settings: Settings, vocab: Vocabulary, models_root: Path
) -> SttEngine:
    if isinstance(cfg, FasterWhisperConfig):
        return FasterWhisperEngine(cfg, models_root)
    if isinstance(cfg, OpenAIConfig):
        keywords = [item.roman for item in vocab.items] if cfg.keywords == "menu" else []
        return OpenAIEngine(cfg, settings.openai_api_key, keywords=keywords)
    if isinstance(cfg, SarvamConfig):
        return SarvamEngine(cfg, settings.sarvam_api_key)
    raise TypeError(f"unknown engine config {type(cfg).__name__}")  # pragma: no cover


def missing_keys(configs: list[EngineConfig], settings: Settings) -> list[str]:
    """Environment variables the chosen API engines need but are unset."""
    missing = set()
    for cfg in configs:
        if isinstance(cfg, OpenAIConfig) and settings.openai_api_key is None:
            missing.add("OPENAI_API_KEY")
        if isinstance(cfg, SarvamConfig) and settings.sarvam_api_key is None:
            missing.add("SARVAM_API_KEY")
    return sorted(missing)
