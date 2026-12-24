"""The voice service's price table must match the dated price files the evals use."""

from pathlib import Path

import yaml

from orderbol_voice import costs


def _yaml(path: Path) -> dict[str, object]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_voice_prices_match_the_eval_price_files(repo_root: Path) -> None:
    models = _yaml(repo_root / "evals/agent/prices.yaml")["models"]
    assert isinstance(models, dict)
    assert dict(costs.LLM_USD_PER_M) == {k: (v["input"], v["output"]) for k, v in models.items()}

    asr = _yaml(repo_root / "evals/asr/prices.yaml")
    fx, prices = asr["fx"], asr["prices"]
    assert isinstance(fx, dict)
    assert isinstance(prices, dict)
    assert fx["usd_inr"] == costs.USD_INR
    keyterms = prices["elevenlabs-scribe-keyterms"]["per_minute"]
    assert dict(costs.STT_INR_PER_MIN) == {
        "elevenlabs-scribe-v3-menu-hints": keyterms * costs.USD_INR,
        "sarvam-saaras-v4-codemix": prices["sarvam-stt"]["per_minute"],
        "whisper-small-hinglish": 0.0,  # runs on our own computer
    }
    assert dict(costs.TRANSCRIBE_USD_PER_MIN) == {
        "gpt-transcribe": prices["openai-gpt-transcribe"]["per_minute"]
    }
    tts = _yaml(repo_root / "evals/asr/synthetic.yaml")["tts_price_inr_per_1k_chars"]
    assert dict(costs.TTS_INR_PER_1K_CHARS) == {"sarvam-bulbul-v4-flash": tts}
