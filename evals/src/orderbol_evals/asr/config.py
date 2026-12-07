"""Versioned configuration of the ASR suite: engines, prices and the synthetic set."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, StringConstraints

from orderbol_evals.asr.paths import ASR_DIR

EngineId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9.-]*$", max_length=60)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FasterWhisperConfig(_Model):
    kind: Literal["faster_whisper"]
    id: EngineId
    repo: str
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    language: str
    compute_type: Literal["int8", "int8_float32", "float32"] = "int8"
    beam_size: Annotated[int, Field(ge=1, le=10)] = 5
    cpu_threads: Annotated[int, Field(ge=0, le=64)] = 0  # 0: CTranslate2 default
    price: str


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


EngineConfig = Annotated[
    FasterWhisperConfig | OpenAIConfig | SarvamConfig, Field(discriminator="kind")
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
    note: str = ""
    source: AnyHttpUrl | None = None

    def per_minute_inr(self, usd_inr: float) -> float | None:
        if self.kind == "local" or self.per_minute is None:
            return None
        return self.per_minute * (usd_inr if self.currency == "USD" else 1.0)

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
