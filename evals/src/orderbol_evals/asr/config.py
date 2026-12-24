"""Versioned configuration of the ASR suite: engines, prices and the synthetic set."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from orderbol_evals.asr.paths import ASR_DIR

EngineId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9.-]*$", max_length=60)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FasterWhisperConfig(_Model):
    kind: Literal["faster_whisper"]
    id: EngineId
    # weights from the Hugging Face Hub, or the project's own (P08) in a folder of the repo
    repo: str | None = None
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")] | None = None
    path: Annotated[str, StringConstraints(pattern=r"^data/[a-z0-9/_-]+$")] | None = None
    language: str
    compute_type: Literal["int8", "int8_float32", "float32"] = "int8"
    beam_size: Annotated[int, Field(ge=1, le=10)] = 5
    cpu_threads: Annotated[int, Field(ge=0, le=64)] = 0  # 0: CTranslate2 default
    price: str

    @model_validator(mode="after")
    def _one_place(self) -> FasterWhisperConfig:
        if (self.path is None) != (self.repo is not None and self.revision is not None):
            raise ValueError(f"{self.id}: give either repo and revision, or path")
        return self


class OpenAIConfig(_Model):
    kind: Literal["openai"]
    id: EngineId
    model: str
    languages: list[str] = Field(min_length=1)
    # "menu": every dish's prompt name as a keyword hint
    keywords: Literal["none", "menu"] = "none"
    price: str


class SarvamConfig(_Model):
    kind: Literal["sarvam"]
    id: EngineId
    model: str
    mode: Literal["transcribe", "translate", "verbatim", "translit", "codemix"]
    language_code: str
    price: str


class ElevenLabsConfig(_Model):
    kind: Literal["elevenlabs"]
    id: EngineId
    model: str
    language_code: str
    # other languages expected in the audio (scribe_v3 only)
    secondary_language_codes: list[str] = Field(default_factory=list)
    # digits or words; None lets the model choose (scribe_v3 only)
    numbers_format: Literal["digits", "words"] | None = None
    # "menu": every dish's prompt name as a keyterm (billed as an add-on)
    keyterms: Literal["none", "menu"] = "none"
    price: str


class DeepgramConfig(_Model):
    kind: Literal["deepgram"]
    id: EngineId
    model: str
    # BCP-47 code, or "multi" for code-switching
    language: str
    # bias "multi" detection toward these languages (ignored otherwise)
    language_hints: list[str] = Field(default_factory=list)
    # "menu-words": each distinct word of the dishes' prompt names as a keyterm,
    # minus keyterm_skip (billed as an add-on). Whole dish names do not fit
    # Deepgram's 500-token keyterm cap.
    keyterms: Literal["none", "menu-words"] = "none"
    # plain English words that need no boost (Deepgram advises against common words)
    keyterm_skip: list[str] = Field(default_factory=list)
    price: str

    @model_validator(mode="after")
    def _hints_need_multi(self) -> DeepgramConfig:
        if self.language_hints and self.language != "multi":
            raise ValueError(f"{self.id}: language_hints only apply with language: multi")
        if self.keyterm_skip and self.keyterms == "none":
            raise ValueError(f"{self.id}: keyterm_skip only applies with keyterms: menu-words")
        return self


class GroqConfig(_Model):
    kind: Literal["groq"]
    id: EngineId
    model: str
    language: str
    # requests are spaced to stay under the account's rate limit (free tier: 20/min)
    requests_per_minute: Annotated[int, Field(ge=1, le=1000)] = 20
    price: str


EngineConfig = Annotated[
    FasterWhisperConfig
    | OpenAIConfig
    | SarvamConfig
    | ElevenLabsConfig
    | DeepgramConfig
    | GroqConfig,
    Field(discriminator="kind"),
]


class EnginesFile(_Model):
    version: int
    engines: list[EngineConfig] = Field(min_length=1)

    def by_id(self, ids: list[str] | None) -> list[EngineConfig]:
        known = {e.id: e for e in self.engines}
        if len(known) != len(self.engines):
            raise ValueError("engines.yaml: duplicate engine id")
        if not ids:
            return list(self.engines)
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise ValueError(f"unknown engine(s) {unknown}; known: {sorted(known)}")
        return [known[i] for i in ids]


class Price(_Model):
    # "local" engines run on the dev machine and have no API price
    kind: Literal["api", "local"]
    currency: Literal["USD", "INR"] | None = None
    per_minute: Annotated[float, Field(ge=0)] | None = None
    # shortest duration a request is billed for (e.g. Groq bills at least 10 s)
    min_billed_seconds: Annotated[float, Field(ge=0)] = 0.0
    note: str = ""
    source: AnyHttpUrl | None = None

    def per_minute_inr(self, usd_inr: float) -> float | None:
        if self.kind == "local" or self.per_minute is None:
            return None
        return self.per_minute * (usd_inr if self.currency == "USD" else 1.0)

    def billed_minutes(self, durations_ms: Iterable[int]) -> float:
        """Minutes billed for one request per clip, applying the minimum per request."""
        return sum(max(d / 1000, self.min_billed_seconds) for d in durations_ms) / 60

    def cost_inr(self, durations_ms: Iterable[int], usd_inr: float) -> float | None:
        inr = self.per_minute_inr(usd_inr)
        return None if inr is None else self.billed_minutes(durations_ms) * inr

    def label(self) -> str:
        if self.kind == "local" or self.per_minute is None:
            return "local"
        symbol = "$" if self.currency == "USD" else "₹"
        return f"{symbol}{self.per_minute:g}/min"


class FxRate(_Model):
    usd_inr: Annotated[float, Field(gt=0)]
    date: dt.date
    source: AnyHttpUrl


class PricesFile(_Model):
    checked_on: dt.date
    fx: FxRate
    prices: dict[str, Price]


class SyntheticFile(_Model):
    version: int
    provider: Literal["sarvam"]
    model: str
    language_code: str
    sample_rate: Literal[16000]
    prompts: Annotated[int, Field(ge=1)]
    voices: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+$")]] = Field(min_length=1)
    tts_price_inr_per_1k_chars: Annotated[float, Field(ge=0)]
    price_source: AnyHttpUrl


def _load(path: Path) -> object:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_engines(asr_dir: Path = ASR_DIR) -> EnginesFile:
    engines = EnginesFile.model_validate(_load(asr_dir / "engines.yaml"))
    prices = load_prices(asr_dir)
    for engine in engines.engines:
        if engine.price not in prices.prices:
            raise ValueError(f"engines.yaml: {engine.id} names unknown price {engine.price!r}")
    return engines


def load_prices(asr_dir: Path = ASR_DIR) -> PricesFile:
    return PricesFile.model_validate(_load(asr_dir / "prices.yaml"))


def load_synthetic(asr_dir: Path = ASR_DIR) -> SyntheticFile:
    return SyntheticFile.model_validate(_load(asr_dir / "synthetic.yaml"))
