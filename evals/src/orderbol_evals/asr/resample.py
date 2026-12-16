"""Resample mono 16-bit PCM (numpy): windowed-sinc low-pass, then interpolation.

Used only when a microphone cannot be opened at 16 kHz and records at its own
rate instead; the dataset is always stored at exactly 16 kHz.
"""

from __future__ import annotations

import numpy as np

TAPS = 129


def resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    if src_rate <= 0 or dst_rate <= 0:
        raise ValueError("sample rates must be positive")
    if src_rate == dst_rate or not pcm:
        return pcm
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    if dst_rate < src_rate:
        # low-pass at 90% of the new Nyquist frequency, in cycles per input sample
        cutoff = 0.5 * dst_rate / src_rate * 0.9
        n = np.arange(TAPS) - (TAPS - 1) / 2
        kernel = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(TAPS)
        kernel /= kernel.sum()
        x = np.convolve(x, kernel, mode="same")
    out_len = int(len(x) * dst_rate / src_rate)
    positions = np.arange(out_len) * (src_rate / dst_rate)
    y = np.interp(positions, np.arange(len(x)), x)
    return bytes(np.clip(np.round(y), -32768, 32767).astype("<i2").tobytes())
