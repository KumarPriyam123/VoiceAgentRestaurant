"""What a phone line does to speech: 8 kHz, 300 to 3400 Hz, 8-bit mu-law (ITU-T G.711).

Used to score engines on phone audio (P15) and to make training clips sound like
calls (P08). Only numpy, so that the training code can import it from a bare clone.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

WIDE_RATE = 16_000
LOW_HZ, HIGH_HZ = 300.0, 3_400.0
TAPS = 255

_BIAS = 0x84
_CLIP = 32_635

Int16 = npt.NDArray[np.int16]
UInt8 = npt.NDArray[np.uint8]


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


def _band_pass() -> npt.NDArray[np.float64]:
    n = np.arange(TAPS) - (TAPS - 1) / 2

    def low_pass(hz: float) -> npt.NDArray[np.float64]:
        cutoff = hz / WIDE_RATE
        kernel: npt.NDArray[np.float64] = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(TAPS)
        return kernel / kernel.sum()

    return low_pass(HIGH_HZ) - low_pass(LOW_HZ)


def _filtered(x: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    """Band-passed, same length (``mode="same"`` would lengthen clips shorter than the filter)."""
    full = np.convolve(x, _band_pass(), mode="full")
    start = (TAPS - 1) // 2
    return full[start : start + len(x)]


def _samples(x: npt.NDArray[np.float64]) -> Int16:
    out: Int16 = np.clip(np.round(x), -32768, 32767).astype(np.int16)
    return out


def phone_pcm16(pcm: bytes) -> bytes:
    """16 kHz mono speech as it sounds after a phone call: same rate, same length."""
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    if not len(x):
        return b""
    # nothing is left above 4 kHz, so every second sample is enough: that is 8 kHz
    line = mulaw_decode(mulaw_encode(_samples(_filtered(x))[::2]))
    # back to 16 kHz: zeros in between, then the filter removes the mirror image above 4 kHz
    wide = np.zeros(len(x))
    wide[::2] = 2.0 * line
    return bytes(_samples(_filtered(wide)).astype("<i2").tobytes())
