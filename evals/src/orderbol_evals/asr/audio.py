"""WAV helpers (stdlib only): the dataset format is 16 kHz, mono, 16-bit PCM."""

from __future__ import annotations

import hashlib
import io
import math
import os
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH = 2  # bytes, signed 16-bit
FULL_SCALE = 32768.0


class AudioFormatError(ValueError):
    pass


@dataclass(frozen=True)
class WavInfo:
    sample_rate: int
    channels: int
    sample_width: int
    frames: int

    @property
    def duration_ms(self) -> int:
        return round(self.frames * 1000 / self.sample_rate) if self.sample_rate else 0

    @property
    def is_dataset_format(self) -> bool:
        return (self.sample_rate, self.channels, self.sample_width) == (
            SAMPLE_RATE,
            CHANNELS,
            SAMPLE_WIDTH,
        )


def wav_info(data: bytes) -> WavInfo:
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            return WavInfo(
                wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getnframes()
            )
    except (wave.Error, EOFError) as exc:
        raise AudioFormatError(f"not a PCM WAV file: {exc}") from exc


def pcm_frames(data: bytes) -> bytes:
    with wave.open(io.BytesIO(data), "rb") as wav:
        return wav.readframes(wav.getnframes())


def require_dataset_format(data: bytes) -> WavInfo:
    info = wav_info(data)
    if not info.is_dataset_format:
        raise AudioFormatError(
            f"expected {SAMPLE_RATE} Hz mono 16-bit PCM, got {info.sample_rate} Hz, "
            f"{info.channels} channel(s), {8 * info.sample_width}-bit"
        )
    return info


def wav_bytes(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Wrap mono 16-bit PCM in a WAV container."""
    if len(pcm) % SAMPLE_WIDTH:
        raise AudioFormatError("PCM length is not a whole number of 16-bit samples")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(CHANNELS)
        wav.setsampwidth(SAMPLE_WIDTH)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return buf.getvalue()


def write_atomic(path: Path, data: bytes) -> None:
    """Write via a temporary file and rename, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Levels:
    peak_dbfs: float
    rms_dbfs: float
    clipped_fraction: float

    def problems(self, duration_ms: int) -> list[str]:
        found = []
        if duration_ms < 700:
            found.append("too short")
        if self.rms_dbfs < -45:
            found.append("too quiet (check the microphone)")
        if self.clipped_fraction > 0.001:
            found.append("clipping (move back from the microphone)")
        return found


def _dbfs(value: float) -> float:
    return 20 * math.log10(value / FULL_SCALE) if value > 0 else -120.0


def levels(pcm: bytes) -> Levels:
    """Peak and RMS level of mono 16-bit PCM (little-endian)."""
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % SAMPLE_WIDTH])
    if not samples:
        return Levels(-120.0, -120.0, 0.0)
    peak = max(abs(s) for s in samples)
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    clipped = sum(1 for s in samples if abs(s) >= 32767) / len(samples)
    return Levels(_dbfs(peak), _dbfs(rms), clipped)
