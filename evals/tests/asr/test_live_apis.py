"""Opt-in live smoke tests (LIVE=1): one short call per provider, a few paise.

They check that the pinned request shapes still work against the real APIs:
Sarvam text-to-speech makes a clip, then each API engine transcribes it. The
menu-hint variants run here because their keyterm fields are the least
certain part of each request. A test whose key is not set is skipped.

Run them with ``scripts/asr.sh live``: settings read the environment, not
``.env``, and the script loads ``.env`` first. Each test prints what the engine
heard (pytest ``-s``).
"""

import os
from pathlib import Path

import pytest
from asr_testkit import vocab
from pydantic import SecretStr

from orderbol_evals.asr.config import load_engines, load_synthetic
from orderbol_evals.asr.engines import build_engine
from orderbol_evals.asr.engines.base import Clip
from orderbol_evals.asr.paths import DEFAULT_DATA_DIR
from orderbol_evals.asr.tts import SarvamTts
from orderbol_evals.settings import Settings

pytestmark = pytest.mark.skipif(
    os.environ.get("LIVE") != "1", reason="live API smoke test (paid): set LIVE=1"
)

TEXT = "एक मसाला चाय और दो समोसे"


def need(key: SecretStr | None, name: str) -> None:
    if key is None:
        pytest.skip(f"{name} not set (run via scripts/asr.sh live, which loads .env)")


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Clip:
    settings = Settings()
    need(settings.sarvam_api_key, "SARVAM_API_KEY (makes the test clip)")
    cfg = load_synthetic()
    tts = SarvamTts(cfg, settings.sarvam_api_key)
    try:
        data = tts.synthesize(TEXT, cfg.voices[0])
    finally:
        tts.close()
    path: Path = tmp_path_factory.mktemp("live") / "live.wav"
    path.write_bytes(data)
    return Clip("live", path, 2000)


@pytest.mark.parametrize(
    ("engine_id", "key_name"),
    [
        ("sarvam-saaras-v4-codemix", "SARVAM_API_KEY"),
        ("openai-gpt-transcribe", "OPENAI_API_KEY"),
        ("elevenlabs-scribe-v3-menu-hints", "ELEVENLABS_API_KEY"),
        ("deepgram-nova3-multi-menu-hints", "DEEPGRAM_API_KEY"),
        ("groq-whisper-large-v3", "GROQ_API_KEY"),
    ],
)
def test_engine_transcribes(clip: Clip, engine_id: str, key_name: str) -> None:
    settings = Settings()
    need(getattr(settings, key_name.lower()), key_name)
    cfg = next(e for e in load_engines().engines if e.id == engine_id)
    engine = build_engine(cfg, settings, vocab(), DEFAULT_DATA_DIR / "models")
    engine.warm_up()
    try:
        text = engine.transcribe(clip)
    finally:
        engine.close()
    # shown with pytest -s (scripts/asr.sh live): what each engine heard
    print(f"\n  said:  {TEXT}\n  heard: {text}")  # noqa: T201
    assert text.strip()
