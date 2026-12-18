"""Cost estimates per call: the arithmetic, and no estimate when a price is unknown."""

import pytest

from orderbol_voice.costs import USD_INR, RealtimeUsage, paise, pipeline_a, pipeline_b

TTS = "sarvam-bulbul-v4-flash"


def test_pipeline_a_adds_listening_thinking_and_speaking() -> None:
    cost = pipeline_a(
        stt="sarvam-saaras-v4-codemix",
        stt_ms=60_000,
        tts=TTS,
        tts_chars=500,
        llm={"gpt-6.2-sol": (100_000, 10_000), "gpt-6-luna": (10_000, 0)},
    )
    # 0.49 + (0.2 + 0.1 + 0.001) USD + 500 characters at 2 rupees per thousand
    assert cost == paise(0.49 + 0.301 * USD_INR + 1.0)


def test_pipeline_b_bills_cached_tokens_once_at_the_cached_price() -> None:
    usage = RealtimeUsage(guest_audio_ms=30_000)
    response = {
        "input_token_details": {
            "text_tokens": 2_000,
            "audio_tokens": 1_000,
            "cached_tokens_details": {"text_tokens": 1_500, "audio_tokens": 500},
        },
        "output_token_details": {"text_tokens": 100, "audio_tokens": 400},
    }
    usage.add(response)
    usage.add(response)
    usage.add(None)  # a response without usage
    cost = pipeline_b(
        model="gpt-realtime-2.1",
        transcribe_model="gpt-transcribe",
        usage=usage,
        tts=TTS,
        tts_chars=0,
    )
    per_response = 500 * 4 + 500 * 32 + 2_000 * 0.4 + 100 * 24 + 400 * 64
    assert cost == paise((2 * per_response / 1e6 + 0.0045 / 2) * USD_INR)


@pytest.mark.parametrize("unknown", ["stt", "tts", "llm"])
def test_an_unknown_price_gives_no_estimate(unknown: str) -> None:
    known = {"stt": "sarvam-saaras-v4-codemix", "tts": TTS, "llm": "gpt-6-luna"}
    used = {**known, unknown: "something-new"}
    cost = pipeline_a(
        stt=used["stt"], stt_ms=1, tts=used["tts"], tts_chars=1, llm={used["llm"]: (1, 1)}
    )
    assert cost is None
