"""What a call cost, estimated from what it used and the providers' list prices.

An estimate, not a bill: list prices without GST, free credit or volume discounts. If
the price of anything a call used is unknown, there is no estimate (never a guess).
The prices that the evals also use are checked against their price files by
``tests/test_price_drift.py``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

USD_INR = 93.0431  # RBI reference rate of 2026-12-04, as in evals/asr/prices.yaml

# USD per 1M tokens: input, output. No cache discount, so an upper bound.
LLM_USD_PER_M: Mapping[str, tuple[float, float]] = {
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-6-luna": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
STT_INR_PER_MIN: Mapping[str, float] = {
    "elevenlabs-scribe-v3-menu-hints": 0.0041667 * USD_INR,
    "sarvam-saaras-v4-codemix": 0.49,
}
TTS_INR_PER_1K_CHARS: Mapping[str, float] = {"sarvam-bulbul-v4-flash": 2.0}
TRANSCRIBE_USD_PER_MIN: Mapping[str, float] = {"gpt-transcribe": 0.0045}


@dataclass(frozen=True)
class RealtimePrice:
    """USD per 1M tokens."""

    text_in: float
    audio_in: float
    cached_in: float
    text_out: float
    audio_out: float


# https://developers.openai.com/api/docs/models/gpt-realtime-2.1 (2026-12-16)
REALTIME: Mapping[str, RealtimePrice] = {
    "gpt-realtime-2.1": RealtimePrice(
        text_in=4.00, audio_in=32.00, cached_in=0.40, text_out=24.00, audio_out=64.00
    )
}


@dataclass
class RealtimeUsage:
    """What a realtime session billed, summed over the call. Cached tokens are part of
    the input tokens."""

    text_in: int = 0
    audio_in: int = 0
    cached_text_in: int = 0
    cached_audio_in: int = 0
    text_out: int = 0
    audio_out: int = 0
    guest_audio_ms: float = 0.0

    def add(self, usage: object) -> None:
        """Add one response's ``usage`` object as the API sends it."""
        if not isinstance(usage, dict):
            return
        into = usage.get("input_token_details") or {}
        cached = into.get("cached_tokens_details") or {}
        out = usage.get("output_token_details") or {}
        self.text_in += int(into.get("text_tokens") or 0)
        self.audio_in += int(into.get("audio_tokens") or 0)
        self.cached_text_in += int(cached.get("text_tokens") or 0)
        self.cached_audio_in += int(cached.get("audio_tokens") or 0)
        self.text_out += int(out.get("text_tokens") or 0)
        self.audio_out += int(out.get("audio_tokens") or 0)


def paise(inr: float) -> int:
    """Rounded up to a whole paisa."""
    return math.ceil(round(inr * 100, 6))


def speech_inr(tts: str, chars: int) -> float | None:
    price = TTS_INR_PER_1K_CHARS.get(tts)
    return None if price is None else price * chars / 1000


def pipeline_a(
    *, stt: str, stt_ms: float, tts: str, tts_chars: int, llm: Mapping[str, tuple[int, int]]
) -> int | None:
    """Speech-to-text minutes, model tokens (input, output per model), spoken characters."""
    per_min = STT_INR_PER_MIN.get(stt)
    speech = speech_inr(tts, tts_chars)
    if per_min is None or speech is None or any(m not in LLM_USD_PER_M for m in llm):
        return None
    tokens_usd = sum(
        (n_in * LLM_USD_PER_M[m][0] + n_out * LLM_USD_PER_M[m][1]) / 1e6
        for m, (n_in, n_out) in llm.items()
    )
    return paise(per_min * stt_ms / 60_000 + tokens_usd * USD_INR + speech)


def pipeline_b(
    *, model: str, transcribe_model: str, usage: RealtimeUsage, tts: str, tts_chars: int
) -> int | None:
    """Realtime tokens, transcription of the guest's speech, and our own spoken lines
    (the notice and the read-backs)."""
    price = REALTIME.get(model)
    per_min = TRANSCRIBE_USD_PER_MIN.get(transcribe_model)
    speech = speech_inr(tts, tts_chars)
    if price is None or per_min is None or speech is None:
        return None
    cached = usage.cached_text_in + usage.cached_audio_in
    usd = (
        (usage.text_in - usage.cached_text_in) * price.text_in
        + (usage.audio_in - usage.cached_audio_in) * price.audio_in
        + cached * price.cached_in
        + usage.text_out * price.text_out
        + usage.audio_out * price.audio_out
    ) / 1e6 + per_min * usage.guest_audio_ms / 60_000
    return paise(usd * USD_INR + speech)
