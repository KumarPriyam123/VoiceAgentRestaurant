"""Opt-in live smoke tests (LIVE=1): one short paid call per provider, a few paise.

They check that the pinned request shapes still work against the real APIs:
Sarvam text-to-speech makes a clip, then Sarvam and OpenAI transcribe it.
"""

import os
from pathlib import Path

import pytest

from orderbol_evals.asr.config import OpenAIConfig, SarvamConfig, load_engines, load_synthetic
from orderbol_evals.asr.engines.base import Clip
from orderbol_evals.asr.engines.remote import OpenAIEngine, SarvamEngine
from orderbol_evals.asr.tts import SarvamTts
from orderbol_evals.settings import Settings

pytestmark = pytest.mark.skipif(
    os.environ.get("LIVE") != "1", reason="live API smoke test (paid): set LIVE=1"
)

TEXT = "एक मसाला चाय और दो समोसे"


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Clip:
    cfg = load_synthetic()
    tts = SarvamTts(cfg, Settings().sarvam_api_key)
    try:
        data = tts.synthesize(TEXT, cfg.voices[0])
    finally:
        tts.close()
    path: Path = tmp_path_factory.mktemp("live") / "live.wav"
    path.write_bytes(data)
    return Clip("live", path, 2000)


def test_sarvam_transcribes(clip: Clip) -> None:
    cfg = next(e for e in load_engines().engines if isinstance(e, SarvamConfig))
    engine = SarvamEngine(cfg, Settings().sarvam_api_key)
    engine.warm_up()
    try:
        assert engine.transcribe(clip).strip()
    finally:
        engine.close()


def test_openai_transcribes(clip: Clip) -> None:
    cfg = next(e for e in load_engines().engines if isinstance(e, OpenAIConfig))
    engine = OpenAIEngine(cfg, Settings().openai_api_key)
    engine.warm_up()
    try:
        assert engine.transcribe(clip).strip()
    finally:
        engine.close()
