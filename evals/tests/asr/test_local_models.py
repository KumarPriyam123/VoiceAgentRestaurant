"""faster-whisper with the real pinned weights, when they are on this machine.

Skipped where the weights or the local-asr extra are absent (CI). Catches
breakage between faster-whisper, CTranslate2 and their audio dependencies,
which the fake-model tests cannot.
"""

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from asr_testkit import tone

from orderbol_evals.asr.audio import wav_bytes
from orderbol_evals.asr.config import FasterWhisperConfig, load_engines
from orderbol_evals.asr.engines.base import Clip
from orderbol_evals.asr.engines.local import FasterWhisperEngine, is_downloaded, load_model
from orderbol_evals.settings import Settings

MODELS = Settings().asr_data_dir / "models"
SMALL = next(
    e for e in load_engines().engines if isinstance(e, FasterWhisperConfig) and e.id == "fw-small"
)

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("faster_whisper") is None or not is_downloaded(MODELS, SMALL),
    reason="faster-whisper weights not downloaded (scripts/asr.sh models)",
)


class QuickDecode:
    """The real model, decoding greedily for at most 8 tokens: Whisper's temperature
    fallback on a non-speech clip would otherwise take minutes on a CPU."""

    def __init__(self, model: Any) -> None:
        self.model = model
        self.audio: Any = None

    def transcribe(self, audio: Any, **kwargs: Any) -> tuple[Any, Any]:
        self.audio = audio
        kwargs.update(beam_size=1, temperature=0.0, without_timestamps=True, max_new_tokens=8)
        result: tuple[Any, Any] = self.model.transcribe(audio, **kwargs)
        return result


def test_small_model_loads_and_transcribes_a_dataset_clip(tmp_path: Path) -> None:
    path = tmp_path / "tone.wav"
    path.write_bytes(wav_bytes(tone(1.0)))
    quick: list[QuickDecode] = []

    def factory(cfg: FasterWhisperConfig, model_path: Path) -> QuickDecode:
        quick.append(QuickDecode(load_model(cfg, model_path)))
        return quick[0]

    engine = FasterWhisperEngine(SMALL, MODELS, factory=factory)
    engine.warm_up()
    try:
        assert isinstance(engine.transcribe(Clip("tone", path, 1000)), str)
    finally:
        engine.close()
    assert engine.load_seconds is not None
    # decoded by us, never by faster-whisper's PyAV path (see engines/local.py)
    assert quick[0].audio.shape == (16000,)
