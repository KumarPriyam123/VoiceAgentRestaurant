"""Opt-in live smoke test (LIVE=1, via ``scripts/voice.sh live``): one Sarvam TTS
call, then each configured STT engine transcribes that synthetic clip. A few
paise in all. Synthetic speech only: no guest audio leaves the machine."""

import os
import secrets

import pytest

from orderbol_voice.audio import ms_of
from orderbol_voice.engines import ElevenLabsStt, SarvamStt, SarvamTts
from orderbol_voice.settings import Settings
from pycommon.settings import secret_value

pytestmark = pytest.mark.skipif(
    os.environ.get("LIVE") != "1", reason="live API smoke test (paid): set LIVE=1"
)
SENTENCE = "Do butter naan aur ek masala chai."


def _settings() -> Settings:
    return Settings(
        internal_token_voice=os.environ.get("INTERNAL_TOKEN_VOICE") or secrets.token_hex(24)
    )


async def test_sarvam_speaks_and_both_engines_hear_it() -> None:
    settings = _settings()
    if settings.sarvam_api_key is None:
        pytest.skip("SARVAM_API_KEY not set")
    tts = SarvamTts(secret_value(settings.sarvam_api_key), settings.voice_tts_speaker)
    try:
        pcm = await tts.synthesize(SENTENCE)
    finally:
        await tts.aclose()
    assert 1000 < ms_of(len(pcm)) < 10_000
    sarvam = SarvamStt(secret_value(settings.sarvam_api_key))
    try:
        assert "naan" in (await sarvam.transcribe(pcm)).lower()
    finally:
        await sarvam.aclose()
    if settings.elevenlabs_api_key is not None:
        eleven = ElevenLabsStt(
            secret_value(settings.elevenlabs_api_key), ["Butter Naan", "Masala Chai"]
        )
        try:
            assert "naan" in (await eleven.transcribe(pcm)).lower()
        finally:
            await eleven.aclose()
