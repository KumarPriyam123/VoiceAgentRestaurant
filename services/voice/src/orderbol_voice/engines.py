"""Speech-to-text and text-to-speech engines (async, over HTTP).

Request shapes match the batch APIs measured in P02 (see docs/DECISIONS.md):
ElevenLabs Scribe v3 with the menu's dish names as keyterms, Sarvam Saaras v4
(codemix), and Sarvam Bulbul v4-flash for speech. ``LocalStt`` runs the project's own
Whisper (P08) in this process instead. Every engine takes and returns 16 kHz mono PCM16.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

import httpx2
import numpy as np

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


def load_whisper(folder: Path) -> Any:
    """The model as faster-whisper loads it (the ``local-stt`` extra)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise EngineError("faster-whisper is not installed (the local-stt extra)") from exc
    return WhisperModel(str(folder), device="cpu", compute_type="int8", local_files_only=True)


class LocalStt:
    """The project's fine-tuned whisper-small (P08) on this computer's CPU: free, and the
    guest's voice goes to no other company. Loading takes seconds: create it in a thread."""

    name = "whisper-small-hinglish"

    def __init__(self, folder: Path, load: Callable[[Path], Any] = load_whisper) -> None:
        if not (folder / "model.bin").is_file():
            raise EngineError(f"no speech model in {folder} (ml/asr/README.md)")
        self._model = load(folder)

    def _run(self, pcm: bytes) -> str:
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        segments, _ = self._model.transcribe(
            audio, language="hi", beam_size=1, condition_on_previous_text=False
        )
        return " ".join(s.text.strip() for s in segments).strip()  # decodes while it is read

    async def transcribe(self, pcm: bytes) -> str:
        try:
            return await asyncio.to_thread(self._run, pcm)
        except RuntimeError as exc:  # what CTranslate2 raises
            raise EngineError(f"local stt: {type(exc).__name__}") from exc

    async def aclose(self) -> None:
        self._model = None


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
