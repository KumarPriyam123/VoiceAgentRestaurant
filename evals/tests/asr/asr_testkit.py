"""Shared builders for the ASR eval tests (a uniquely named helper, not a conftest)."""

from __future__ import annotations

import math
from array import array
from functools import cache
from pathlib import Path

from orderbol_evals.asr.audio import SAMPLE_RATE, sha256_bytes, wav_bytes, write_atomic
from orderbol_evals.asr.manifest import Row, Source, audio_path, utt_id
from orderbol_evals.asr.paths import ASR_DIR
from orderbol_evals.asr.prompts import Prompt, read_prompts
from orderbol_evals.asr.vocab import Vocabulary


@cache
def vocab() -> Vocabulary:
    return Vocabulary.load()


@cache
def prompts() -> tuple[Prompt, ...]:
    return tuple(read_prompts(ASR_DIR / "prompts.csv"))


def tone(
    seconds: float = 1.0, freq: float = 440.0, amp: float = 0.3, rate: int = SAMPLE_RATE
) -> bytes:
    """Mono 16-bit PCM sine."""
    n = int(seconds * rate)
    samples = array(
        "h", (round(amp * 32767 * math.sin(2 * math.pi * freq * i / rate)) for i in range(n))
    )
    return samples.tobytes()


def add_clip(
    data_dir: Path, prompt: Prompt, source: Source, speaker: str, pcm: bytes | None = None
) -> Row:
    """Write a WAV for ``prompt`` under ``data_dir`` and return its manifest row."""
    pcm = tone() if pcm is None else pcm
    data = wav_bytes(pcm)
    rel = audio_path(source, speaker, prompt.prompt_id)
    write_atomic(data_dir / rel, data)
    return Row(
        utt_id=utt_id(speaker, prompt.prompt_id),
        source=source,
        speaker_id=speaker,
        prompt_id=prompt.prompt_id,
        path=rel,
        duration_ms=len(pcm) * 1000 // (2 * SAMPLE_RATE),
        sha256=sha256_bytes(data),
        ref_roman=prompt.text_roman,
        ref_deva=prompt.text_deva,
        dish_ids=prompt.dish_ids,
    )


class Script:
    """Scripted answers for ``input``-style prompts; records what was asked."""

    def __init__(self, *answers: str) -> None:
        self._answers = list(answers)
        self.asked: list[str] = []
        self.said: list[str] = []

    def ask(self, question: str) -> str:
        self.asked.append(question)
        if not self._answers:
            raise AssertionError(f"unexpected question: {question!r}")
        return self._answers.pop(0)

    def say(self, line: str) -> None:
        self.said.append(line)

    @property
    def done(self) -> bool:
        return not self._answers
