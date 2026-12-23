"""What a call cost, estimated from what it used and the providers' list prices.

An estimate, not a bill: list prices without GST, free credit or volume discounts. If
the price of anything a call used is unknown, there is no estimate (never a guess).
The prices are in ``prices.toml``, with the day each was read. Those that the evals also
use are checked against their price files by ``tests/test_price_drift.py``.
"""

from __future__ import annotations

import math
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

_PRICES: dict[str, Any] = tomllib.loads(
    files("orderbol_voice").joinpath("prices.toml").read_text(encoding="utf-8")
)
PRICES_AS_OF: str = _PRICES["as_of"].isoformat()
USD_INR: float = _PRICES["usd_inr"]


@dataclass(frozen=True)
class RealtimePrice:
    """USD per 1M tokens."""

    text_in: float
    audio_in: float
    cached_in: float
    text_out: float
    audio_out: float


# USD per 1M tokens: input, output. No cache discount, so an upper bound.
LLM_USD_PER_M: Mapping[str, tuple[float, float]] = {
    p["model"]: (p["input"], p["output"]) for p in _PRICES["llm_usd_per_million_tokens"]
}
STT_INR_PER_MIN: Mapping[str, float] = {
    p["engine"]: p["usd"] * USD_INR if "usd" in p else p["inr"] for p in _PRICES["stt_per_minute"]
}
TTS_INR_PER_1K_CHARS: Mapping[str, float] = {
    p["engine"]: p["inr"] for p in _PRICES["tts_per_1000_characters"]
}
TRANSCRIBE_USD_PER_MIN: Mapping[str, float] = {
    p["model"]: p["usd"] for p in _PRICES["realtime_transcription_per_minute"]
}
REALTIME: Mapping[str, RealtimePrice] = {
    p["model"]: RealtimePrice(
        p["text_in"], p["audio_in"], p["cached_in"], p["text_out"], p["audio_out"]
    )
    for p in _PRICES["realtime_usd_per_million_tokens"]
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


@dataclass(frozen=True)
class CostLine:
    """One thing a call used. ``inr`` is None when its price is unknown."""

    item: str
    engine: str
    quantity: float
    unit: str
    inr: float | None


@dataclass(frozen=True)
class CallCost:
    lines: tuple[CostLine, ...]

    @property
    def paise(self) -> int | None:
        """The whole call, rounded up once, or None if any price is unknown."""
        total = 0.0
        for line in self.lines:
            if line.inr is None:
                return None
            total += line.inr
        return paise(total)

    def usage(self) -> dict[str, Any]:
        """What core stores with the call, so that the total can be checked by hand."""
        return {
            "prices_as_of": PRICES_AS_OF,
            "usd_inr": USD_INR,
            "lines": [
                {
                    "item": line.item,
                    "engine": line.engine,
                    "quantity": round(line.quantity, 3),
                    "unit": line.unit,
                    "inr": None if line.inr is None else round(line.inr, 6),
                }
                for line in self.lines
            ],
        }


def with_summary(
    usage: dict[str, Any] | None, model: str, tokens_in: int, tokens_out: int
) -> tuple[dict[str, Any], int | None]:
    """A stored call's usage and cost once the model that summed it up is counted too."""
    price_in, price_out = LLM_USD_PER_M.get(model, (None, None))
    before = [CostLine(**line) for line in (usage or {}).get("lines", [])]
    cost = CallCost(
        (
            *before,
            _tokens("summary_in", model, tokens_in, price_in),
            _tokens("summary_out", model, tokens_out, price_out),
        )
    )
    return cost.usage(), cost.paise


def paise(inr: float) -> int:
    """Rounded up to a whole paisa."""
    return math.ceil(round(inr * 100, 6))


def _speech(tts: str, chars: int) -> CostLine:
    price = TTS_INR_PER_1K_CHARS.get(tts)
    inr = None if price is None else price * chars / 1000
    return CostLine("text_to_speech", tts, chars, "characters", inr)


def _tokens(item: str, model: str, tokens: int, usd_per_million: float | None) -> CostLine:
    inr = None if usd_per_million is None else tokens * usd_per_million / 1e6 * USD_INR
    return CostLine(item, model, tokens, "tokens", inr)


def pipeline_a(
    *, stt: str, stt_ms: float, tts: str, tts_chars: int, llm: Mapping[str, tuple[int, int]]
) -> CallCost:
    """Speech-to-text minutes, model tokens (input, output per model), spoken characters."""
    per_min = STT_INR_PER_MIN.get(stt)
    heard = None if per_min is None else per_min * stt_ms / 60_000
    lines = [CostLine("speech_to_text", stt, stt_ms / 1000, "seconds", heard)]
    for model, (n_in, n_out) in llm.items():
        in_price, out_price = LLM_USD_PER_M.get(model, (None, None))
        lines.append(_tokens("model_in", model, n_in, in_price))
        lines.append(_tokens("model_out", model, n_out, out_price))
    return CallCost((*lines, _speech(tts, tts_chars)))


def pipeline_b(
    *, model: str, transcribe_model: str, usage: RealtimeUsage, tts: str, tts_chars: int
) -> CallCost:
    """Realtime tokens, transcription of the guest's speech, and our own spoken lines
    (the notice and the read-backs)."""
    price = REALTIME.get(model)
    used = {
        "text_in": usage.text_in - usage.cached_text_in,
        "audio_in": usage.audio_in - usage.cached_audio_in,
        "cached_in": usage.cached_text_in + usage.cached_audio_in,
        "text_out": usage.text_out,
        "audio_out": usage.audio_out,
    }
    lines = [
        _tokens(item, model, tokens, None if price is None else getattr(price, item))
        for item, tokens in used.items()
    ]
    per_min = TRANSCRIBE_USD_PER_MIN.get(transcribe_model)
    heard = None if per_min is None else per_min * usage.guest_audio_ms / 60_000 * USD_INR
    seconds = usage.guest_audio_ms / 1000
    lines.append(CostLine("transcription", transcribe_model, seconds, "seconds", heard))
    return CallCost((*lines, _speech(tts, tts_chars)))
