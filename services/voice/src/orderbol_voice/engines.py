"""Speech-to-text and text-to-speech engines (async, over HTTP).

Request shapes match the batch APIs measured in P02 (see docs/DECISIONS.md):
ElevenLabs Scribe v3 with the menu's dish names as keyterms, Sarvam Saaras v4
(codemix), and Sarvam Bulbul v4-flash for speech. Every engine takes and returns
16 kHz mono PCM16.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from typing import Protocol

import httpx2

from orderbol_voice.audio import AudioFormatError, pcm_of_wav, wav_bytes

ELEVENLABS_STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"
SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"
SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
TIMEOUT_S = 20.0
KEYTERM_MAX = 1000
KEYTERM_CHARS = 50
KEYTERM_WORDS = 5
KEYTERM_FORBIDDEN = set("<>{}[]\\")
TTS_MAX_CHARS = 2500


class EngineError(RuntimeError):
    pass


class Stt(Protocol):
    name: str

    async def transcribe(self, pcm: bytes) -> str: ...

    async def aclose(self) -> None: ...


class Tts(Protocol):
    name: str

    async def synthesize(self, text: str) -> bytes:
        """16 kHz mono PCM16 for one sentence."""
        ...

    async def aclose(self) -> None: ...


def valid_keyterms(names: Sequence[str]) -> list[str]:
    """Dish names that meet ElevenLabs' keyterm rules (others are left out)."""
    out: list[str] = []
    for name in dict.fromkeys(n.strip() for n in names):
        if (
            name
            and len(name) <= KEYTERM_CHARS
            and len(name.split()) <= KEYTERM_WORDS
            and not KEYTERM_FORBIDDEN & set(name)
        ):
            out.append(name)
    return out[:KEYTERM_MAX]


async def _post(client: httpx2.AsyncClient, url: str, what: str, **kwargs: object) -> object:
    try:
        resp = await client.post(url, **kwargs)  # type: ignore[arg-type]
    except httpx2.HTTPError as exc:
        raise EngineError(f"{what}: {type(exc).__name__}") from exc
    if resp.status_code != 200:
        raise EngineError(f"{what}: HTTP {resp.status_code}")
    return resp.json()


class ElevenLabsStt:
    name = "elevenlabs-scribe-v3-menu-hints"

    def __init__(
        self,
        api_key: str,
        keyterms: Sequence[str] = (),
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx2.AsyncClient(
            headers={"xi-api-key": api_key}, timeout=TIMEOUT_S, transport=transport
        )
        self.keyterms = valid_keyterms(keyterms)

    async def transcribe(self, pcm: bytes) -> str:
        data: dict[str, str | list[str]] = {
            "model_id": "scribe_v3",
            "language_code": "hi",
            "secondary_language_codes": ["en"],
            "numbers_format": "digits",
            "tag_audio_events": "false",
            "timestamps_granularity": "none",
        }
        if self.keyterms:
            data["keyterms"] = self.keyterms
        body = await _post(
            self._client,
            ELEVENLABS_STT_URL,
            "elevenlabs stt",
            files={"file": ("utterance.wav", wav_bytes(pcm), "audio/wav")},
            data=data,
        )
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str):
            raise EngineError("elevenlabs stt: response has no text")
        return text.strip()

    async def aclose(self) -> None:
        await self._client.aclose()


class SarvamStt:
    name = "sarvam-saaras-v4-codemix"

    def __init__(self, api_key: str, *, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._client = httpx2.AsyncClient(
            headers={"api-subscription-key": api_key}, timeout=TIMEOUT_S, transport=transport
        )

    async def transcribe(self, pcm: bytes) -> str:
        body = await _post(
            self._client,
            SARVAM_STT_URL,
            "sarvam stt",
            files={"file": ("utterance.wav", wav_bytes(pcm), "audio/wav")},
            data={"model": "saaras:v4", "mode": "codemix", "language_code": "hi-IN"},
        )
        text = body.get("transcript") if isinstance(body, dict) else None
        if not isinstance(text, str):
            raise EngineError("sarvam stt: response has no transcript")
        return text.strip()

    async def aclose(self) -> None:
        await self._client.aclose()


class SarvamTts:
    name = "sarvam-bulbul-v4-flash"

    def __init__(
        self,
        api_key: str,
        speaker: str,
        *,
        pace: float = 1.0,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx2.AsyncClient(
            headers={"api-subscription-key": api_key}, timeout=TIMEOUT_S, transport=transport
        )
        self.speaker = speaker
        self.pace = pace

    async def synthesize(self, text: str) -> bytes:
        if not text.strip():
            return b""
        if len(text) > TTS_MAX_CHARS:
            # Cutting it would count words as spoken that never were (I3).
            raise EngineError(f"sarvam tts: text is longer than {TTS_MAX_CHARS} characters")
        body = await _post(
            self._client,
            SARVAM_TTS_URL,
            "sarvam tts",
            json={
                "text": text,
                "language_code": "hi-IN",
                "speaker": self.speaker,
                "model": "bulbul:v4-flash",
                "speech_sample_rate": 16000,
                "output_audio_codec": "wav",
                "pace": self.pace,
            },
        )
        audios = body.get("audios") if isinstance(body, dict) else None
        if not isinstance(audios, list) or not audios:
            raise EngineError("sarvam tts: response has no audio")
        try:
            return b"".join(pcm_of_wav(base64.b64decode(a, validate=True)) for a in audios)
        except (binascii.Error, AudioFormatError, TypeError) as exc:
            raise EngineError(f"sarvam tts: unexpected audio ({exc})") from exc

    async def aclose(self) -> None:
        await self._client.aclose()
