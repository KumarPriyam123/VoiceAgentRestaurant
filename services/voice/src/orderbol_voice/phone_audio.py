"""Sound of a phone line (P15): 8 kHz, 300 to 3400 Hz, 8-bit mu-law (ITU-T G.711).

A live call uses the conversions between 8 and 16 kHz; ``phone_pcm16`` puts a clip through
the same ones, to score speech recognition on phone audio (P15) and to make training clips
sound like calls (P08). Only numpy, so that ``ml/asr/train.py`` can import it from a bare
clone.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

WIDE_RATE = 16_000
LINE_RATE = 8_000
LOW_HZ, HIGH_HZ = 300.0, 3_400.0  # what a phone network lets through
CUTOFF_HZ = 3_700.0  # of our own conversions: below half of 8 kHz with room to fall off

_BIAS = 0x84
_CLIP = 32_635

Int16 = npt.NDArray[np.int16]
UInt8 = npt.NDArray[np.uint8]
Float = npt.NDArray[np.float64]


def mulaw_encode(samples: Int16) -> UInt8:
    x = samples.astype(np.int32)
    sign = np.where(x < 0, 0x80, 0)
    magnitude = np.minimum(np.abs(x), _CLIP) + _BIAS
    # position of the highest set bit above bit 7: 0..7
    exponent = np.floor(np.log2(magnitude)).astype(np.int32) - 7
    mantissa = (magnitude >> (exponent + 3)) & 0x0F
    code: UInt8 = (~(sign | (exponent << 4) | mantissa) & 0xFF).astype(np.uint8)
    return code


def mulaw_decode(codes: UInt8) -> Int16:
    inverted = ~codes.astype(np.int32) & 0xFF
    exponent = (inverted >> 4) & 0x07
    magnitude = (((inverted & 0x0F) << 3) + _BIAS) << exponent
    x = magnitude - _BIAS
    out: Int16 = np.where(inverted & 0x80, -x, x).astype(np.int16)
    return out


def _low_pass(hz: float, taps: int) -> Float:
    """A windowed-sinc filter for 16 kHz audio."""
    n = np.arange(taps) - (taps - 1) / 2
    cutoff = hz / WIDE_RATE
    kernel: Float = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
    return kernel / kernel.sum()


_HALF_BAND = _low_pass(CUTOFF_HZ, 101)
_NETWORK = _low_pass(HIGH_HZ, 255) - _low_pass(LOW_HZ, 255)


def _filtered(x: Float, kernel: Float) -> Float:
    """Same length and not delayed (``mode="same"`` would lengthen very short clips)."""
    full = np.convolve(x, kernel, mode="full")
    start = (len(kernel) - 1) // 2
    return full[start : start + len(x)]


def _samples(x: Float) -> Int16:
    out: Int16 = np.clip(np.round(x), -32768, 32767).astype(np.int16)
    return out


class Upsampler:
    """8 kHz to 16 kHz for a stream that arrives in pieces; 3 ms behind."""

    def __init__(self) -> None:
        self._tail: Float = np.zeros(len(_HALF_BAND) - 1)

    def feed(self, samples: Int16) -> Int16:
        # zeros in between, then the filter removes the mirror image above 4 kHz
        wide = np.zeros(2 * len(samples))
        wide[::2] = 2.0 * samples
        x = np.concatenate([self._tail, wide])
        self._tail = x[len(x) - len(self._tail) :]
        return _samples(np.convolve(x, _HALF_BAND, mode="valid"))


def downsample(samples: Int16) -> Int16:
    """A whole clip from 16 kHz to 8 kHz."""
    if not len(samples):
        return samples
    return _samples(_filtered(samples.astype(np.float64), _HALF_BAND)[::2])


def phone_pcm16(pcm: bytes) -> bytes:
    """16 kHz speech as the service gets it from a phone call: same rate, same length."""
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    if not len(x):
        return b""
    line = mulaw_decode(mulaw_encode(_samples(_filtered(x, _NETWORK)[::2])))
    return bytes(Upsampler().feed(line)[: len(x)].astype("<i2").tobytes())
