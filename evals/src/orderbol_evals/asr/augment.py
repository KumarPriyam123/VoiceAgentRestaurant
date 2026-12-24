"""Changes made to training clips while a speech model trains (P08): speed, the noise of
a busy restaurant, a phone line. Never applied to test clips.

The noise is made from the training set itself: several other clips played at once sound
like a full room, and need no further data set with a licence of its own. Only numpy, so
that ``ml/asr/train.py`` can import it from a bare clone.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from orderbol_evals.asr.telephone import phone_pcm16

Audio = npt.NDArray[np.float32]


@dataclass(frozen=True)
class Augmentation:
    """How often each change is made, and how strong it is."""

    speed_share: float = 0.5
    speed_range: tuple[float, float] = (0.9, 1.1)
    noise_share: float = 0.5
    snr_db_range: tuple[float, float] = (5.0, 20.0)
    phone_share: float = 0.25


def _level(audio: Audio) -> float:
    return float(np.sqrt(np.mean(np.square(audio)))) if len(audio) else 0.0


def change_speed(audio: Audio, factor: float) -> Audio:
    """Faster (above 1) or slower speech; the pitch moves with it."""
    if factor <= 0:
        raise ValueError("speed factor must be positive")
    if not len(audio):
        return audio
    length = max(1, round(len(audio) / factor))
    positions = np.linspace(0, len(audio) - 1, length)
    return np.interp(positions, np.arange(len(audio)), audio).astype(np.float32)


def babble(voices: Sequence[Audio], length: int, rng: np.random.Generator) -> Audio:
    """Several voices talking over each other, each at the same loudness."""
    mix = np.zeros(length, dtype=np.float32)
    for voice in voices:
        level = _level(voice)
        if level > 0:
            start = int(rng.integers(len(voice)))
            looped = np.take(voice, np.arange(start, start + length), mode="wrap")
            mix += looped / np.float32(level)
    return mix


def add_noise(audio: Audio, noise: Audio, snr_db: float) -> Audio:
    """Mix ``noise`` in so that the speech is ``snr_db`` decibels louder; never clips."""
    speech, level = _level(audio), _level(noise)
    if speech == 0 or level == 0:
        return audio
    mixed = audio + noise * (speech / level / 10 ** (snr_db / 20))
    peak = float(np.abs(mixed).max())
    return (mixed / peak if peak > 1 else mixed).astype(np.float32)


def phone(audio: Audio) -> Audio:
    pcm = np.clip(np.round(audio * 32767), -32768, 32767).astype("<i2").tobytes()
    return (np.frombuffer(phone_pcm16(pcm), dtype="<i2") / 32768).astype(np.float32)


def augment(
    audio: Audio, others: Sequence[Audio], rng: np.random.Generator, how: Augmentation
) -> Audio:
    """One random version of a clip. ``others`` are clips to make the room's noise from."""
    if rng.random() < how.speed_share:
        audio = change_speed(audio, float(rng.uniform(*how.speed_range)))
    if others and rng.random() < how.noise_share:
        noise = babble(others, len(audio), rng)
        audio = add_noise(audio, noise, float(rng.uniform(*how.snr_db_range)))
    if rng.random() < how.phone_share:
        audio = phone(audio)
    return audio
