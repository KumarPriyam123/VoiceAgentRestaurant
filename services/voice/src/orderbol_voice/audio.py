"""PCM16 helpers. Every audio stream in the voice service is 16 kHz, mono,
16-bit little-endian PCM: what the browser sends, what STT receives, what TTS
returns and what is recorded."""

from __future__ import annotations

import io
import wave

import numpy as np
import numpy.typing as npt

SAMPLE_RATE = 16_000
BYTES_PER_SAMPLE = 2
FRAME_MS = 20
FRAME_BYTES = SAMPLE_RATE * FRAME_MS // 1000 * BYTES_PER_SAMPLE  # 640
MAX_CLIENT_FRAME_BYTES = 8 * FRAME_BYTES  # a client may batch up to 160 ms


class AudioFormatError(ValueError):
    pass


def ms_of(pcm_bytes: int) -> float:
    return pcm_bytes / BYTES_PER_SAMPLE / SAMPLE_RATE * 1000


def bytes_for_ms(ms: float) -> int:
    return int(ms * SAMPLE_RATE / 1000) * BYTES_PER_SAMPLE


def to_float(pcm: bytes) -> npt.NDArray[np.float32]:
    """PCM16 bytes as float32 samples in [-1, 1)."""
    if len(pcm) % BYTES_PER_SAMPLE:
        raise AudioFormatError("PCM16 needs an even number of bytes")
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def wav_bytes(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(BYTES_PER_SAMPLE)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def pcm_of_wav(data: bytes) -> bytes:
    """The PCM frames of a 16 kHz mono 16-bit WAV; anything else is refused."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (
                1,
                BYTES_PER_SAMPLE,
                SAMPLE_RATE,
            ):
                raise AudioFormatError(
                    f"expected 16 kHz mono 16-bit, got {w.getframerate()} Hz, "
                    f"{w.getnchannels()} channel(s), {8 * w.getsampwidth()}-bit"
                )
            return w.readframes(w.getnframes())
    except (wave.Error, EOFError) as exc:
        raise AudioFormatError(f"not a WAV file ({exc})") from exc


def tone(ms: float, freq: float = 440.0, amplitude: float = 0.3) -> bytes:
    """A sine tone (test speech stand-in and fake TTS output)."""
    n = int(SAMPLE_RATE * ms / 1000)
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    samples = (amplitude * np.sin(2 * np.pi * freq * t) * 32767).astype("<i2")
    return samples.tobytes()


def silence(ms: float) -> bytes:
    return b"\x00\x00" * int(SAMPLE_RATE * ms / 1000)
