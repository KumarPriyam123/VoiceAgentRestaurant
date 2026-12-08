"""HTTP speech-to-text engines: OpenAI, Sarvam, ElevenLabs, Deepgram and Groq.

Both are called over plain HTTPS with httpx2 rather than the vendors' SDKs: one
HTTP client for the whole repo, and tests fake the transport. Request fields
follow the providers' REST references (links in docs/DECISIONS.md).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

import httpx2
from pydantic import SecretStr

from orderbol_evals.asr.config import (
    DeepgramConfig,
    ElevenLabsConfig,
    GroqConfig,
    OpenAIConfig,
    SarvamConfig,
)
from orderbol_evals.asr.engines.base import (
    CallStats,
    Clip,
    EngineError,
    Pacer,
    RetryPolicy,
    post_with_retries,
)

OPENAI_URL = "https://api.openai.com/v1/audio/transcriptions"
SARVAM_URL = "https://api.sarvam.ai/speech-to-text"
ELEVENLABS_URL = "https://api.elevenlabs.io/v1/speech-to-text"
DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"
GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
TIMEOUT_S = 60.0


def _require_key(key: SecretStr | None, name: str) -> str:
    if key is None or not key.get_secret_value():
        raise EngineError(f"{name} is not set; add it to .env to run this engine")
    return key.get_secret_value()


class OpenAIEngine:
    def __init__(
        self,
        cfg: OpenAIConfig,
        api_key: SecretStr | None,
        keywords: Sequence[str] = (),
        transport: httpx2.BaseTransport | None = None,
        retry: RetryPolicy | None = None,
    ) -> None:
        self.id = cfg.id
        self.cfg = cfg
        self._key = api_key
        self._keywords = list(keywords) if cfg.keywords == "menu" else []
        for word in self._keywords:
            if any(ch in word for ch in "<>\r\n"):
                raise ValueError(f"keyword {word!r} has a character the API rejects")
        self._transport = transport
        self._retry = retry or RetryPolicy()
        self._client: httpx2.Client | None = None
        self.last_call: CallStats | None = None

    def describe(self) -> Mapping[str, object]:
        return {
            "provider": "openai",
            "endpoint": OPENAI_URL,
            "model": self.cfg.model,
            "languages": self.cfg.languages,
            "keywords": len(self._keywords),
        }

    def warm_up(self) -> None:
        key = _require_key(self._key, "OPENAI_API_KEY")
        self._client = httpx2.Client(
            headers={"Authorization": f"Bearer {key}"},
            timeout=TIMEOUT_S,
            transport=self._transport,
        )

    def transcribe(self, clip: Clip) -> str:
        if self._client is None:
            raise EngineError("warm_up() was not called")
        data: dict[str, str | list[str]] = {
            "model": self.cfg.model,
            "response_format": "json",
            "languages[]": list(self.cfg.languages),
        }
        if self._keywords:
            data["keywords[]"] = self._keywords
        response, self.last_call = post_with_retries(
            self._client,
            OPENAI_URL,
            retry=self._retry,
            what=f"{self.id} {clip.utt_id}",
            files={"file": (clip.path.name, clip.read(), "audio/wav")},
            data=data,
        )
        text = response.json().get("text")
        if not isinstance(text, str):
            raise EngineError(f"{self.id} {clip.utt_id}: response has no text")
        return text

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None


class SarvamEngine:
    def __init__(
        self,
        cfg: SarvamConfig,
        api_key: SecretStr | None,
        transport: httpx2.BaseTransport | None = None,
        retry: RetryPolicy | None = None,
    ) -> None:
        self.id = cfg.id
        self.cfg = cfg
        self._key = api_key
        self._transport = transport
        self._retry = retry or RetryPolicy()
        self._client: httpx2.Client | None = None
        self.last_call: CallStats | None = None

    def describe(self) -> Mapping[str, object]:
        return {
            "provider": "sarvam",
            "endpoint": SARVAM_URL,
            "model": self.cfg.model,
            "mode": self.cfg.mode,
            "language_code": self.cfg.language_code,
        }

    def warm_up(self) -> None:
        key = _require_key(self._key, "SARVAM_API_KEY")
        self._client = httpx2.Client(
            headers={"api-subscription-key": key},
            timeout=TIMEOUT_S,
            transport=self._transport,
        )

    def transcribe(self, clip: Clip) -> str:
        if self._client is None:
            raise EngineError("warm_up() was not called")
        response, self.last_call = post_with_retries(
            self._client,
            SARVAM_URL,
            retry=self._retry,
            what=f"{self.id} {clip.utt_id}",
            files={"file": (clip.path.name, clip.read(), "audio/wav")},
            data={
                "model": self.cfg.model,
                "mode": self.cfg.mode,
                "language_code": self.cfg.language_code,
            },
        )
        text = response.json().get("transcript")
        if not isinstance(text, str):
            raise EngineError(f"{self.id} {clip.utt_id}: response has no transcript")
        return text

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None


class _HttpEngine:
    """Shared client lifecycle: the key is checked and the client built in warm_up()."""

    key_name = ""

    def __init__(
        self,
        engine_id: str,
        api_key: SecretStr | None,
        transport: httpx2.BaseTransport | None,
        retry: RetryPolicy | None,
    ) -> None:
        self.id = engine_id
        self._key = api_key
        self._transport = transport
        self._retry = retry or RetryPolicy()
        self._client: httpx2.Client | None = None
        self.last_call: CallStats | None = None

    def _auth_headers(self, key: str) -> dict[str, str]:
        raise NotImplementedError

    def warm_up(self) -> None:
        key = _require_key(self._key, self.key_name)
        self._client = httpx2.Client(
            headers=self._auth_headers(key), timeout=TIMEOUT_S, transport=self._transport
        )

    def _post(
        self,
        url: str,
        clip: Clip,
        *,
        files: Mapping[str, tuple[str, bytes, str]] | None = None,
        data: Mapping[str, str | list[str]] | None = None,
        params: Sequence[tuple[str, str]] | None = None,
        content: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, object]:
        if self._client is None:
            raise EngineError("warm_up() was not called")
        response, self.last_call = post_with_retries(
            self._client,
            url,
            retry=self._retry,
            what=f"{self.id} {clip.utt_id}",
            files=files,
            data=data,
            params=params,
            content=content,
            headers=headers,
        )
        try:
            body = response.json()
        except ValueError as exc:
            raise EngineError(f"{self.id} {clip.utt_id}: response is not JSON") from exc
        if not isinstance(body, dict):
            raise EngineError(f"{self.id} {clip.utt_id}: unexpected response")
        return body

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None


def _text_field(body: dict[str, object], field: str, engine: str, clip: Clip) -> str:
    text = body.get(field)
    if not isinstance(text, str):
        raise EngineError(f"{engine} {clip.utt_id}: response has no {field}")
    return text


ELEVENLABS_KEYTERM_MAX = 1000
ELEVENLABS_KEYTERM_CHARS = 50
ELEVENLABS_KEYTERM_WORDS = 5
ELEVENLABS_KEYTERM_FORBIDDEN = set("<>{}[]\\")


class ElevenLabsEngine(_HttpEngine):
    """ElevenLabs Scribe, batch ``POST /v1/speech-to-text`` (multipart)."""

    key_name = "ELEVENLABS_API_KEY"

    def __init__(
        self,
        cfg: ElevenLabsConfig,
        api_key: SecretStr | None,
        keyterms: Sequence[str] = (),
        transport: httpx2.BaseTransport | None = None,
        retry: RetryPolicy | None = None,
    ) -> None:
        super().__init__(cfg.id, api_key, transport, retry)
        self.cfg = cfg
        self._keyterms = list(keyterms) if cfg.keyterms == "menu" else []
        if len(self._keyterms) > ELEVENLABS_KEYTERM_MAX:
            raise ValueError(f"{cfg.id}: more than {ELEVENLABS_KEYTERM_MAX} keyterms")
        for term in self._keyterms:
            if (
                len(term) > ELEVENLABS_KEYTERM_CHARS
                or len(term.split()) > ELEVENLABS_KEYTERM_WORDS
                or ELEVENLABS_KEYTERM_FORBIDDEN & set(term)
            ):
                raise ValueError(f"keyterm {term!r} breaks the API's keyterm rules")

    def _auth_headers(self, key: str) -> dict[str, str]:
        return {"xi-api-key": key}

    def describe(self) -> Mapping[str, object]:
        return {
            "provider": "elevenlabs",
            "endpoint": ELEVENLABS_URL,
            "model": self.cfg.model,
            "language_code": self.cfg.language_code,
            "secondary_language_codes": self.cfg.secondary_language_codes,
            "numbers_format": self.cfg.numbers_format,
            "keyterms": len(self._keyterms),
            "tag_audio_events": False,
        }

    def transcribe(self, clip: Clip) -> str:
        data: dict[str, str | list[str]] = {
            "model_id": self.cfg.model,
            "language_code": self.cfg.language_code,
            # "(laughs)"-style tags would count as inserted words
            "tag_audio_events": "false",
            "timestamps_granularity": "none",
        }
        if self.cfg.secondary_language_codes:
            # a list is sent as one form field per value, as the API requires
            data["secondary_language_codes"] = list(self.cfg.secondary_language_codes)
        if self.cfg.numbers_format:
            data["numbers_format"] = self.cfg.numbers_format
        if self._keyterms:
            data["keyterms"] = self._keyterms
        body = self._post(
            ELEVENLABS_URL,
            clip,
            files={"file": (clip.path.name, clip.read(), "audio/wav")},
            data=data,
        )
        return _text_field(body, "text", self.id, clip)


DEEPGRAM_KEYTERM_MAX = 100
DEEPGRAM_KEYTERM_TOKENS = 500


def deepgram_keyterm_tokens(terms: Sequence[str]) -> int:
    """Upper estimate of the tokens Deepgram counts against its 500-token keyterm cap.

    The tokenizer is not published. Probing nova-3 on 2026-12-08 with menu terms
    put every accept/reject boundary at about 4.4 tokens per keyterm plus one per
    2.8 characters (56 dish names / 706 chars fit, 57 / 720 did not; 80 single
    words / 417 chars fit, 81 / 422 did not). This rounds both rates up so it
    never under-counts those cases; a list it accepts can still be refused, which
    the live test checks.
    """
    return 5 * len(terms) + math.ceil(sum(len(t) for t in terms) / 2.5)


def deepgram_menu_words(names: Sequence[str], skip: Sequence[str]) -> list[str]:
    """Distinct words of the dish names, first-seen order, minus the skip list."""
    words = list(dict.fromkeys(w for name in names for w in name.split()))
    unknown = sorted(set(skip) - set(words))
    if unknown:
        raise ValueError(f"keyterm_skip words not in any dish name: {', '.join(unknown)}")
    return [w for w in words if w not in set(skip)]


class DeepgramEngine(_HttpEngine):
    """Deepgram pre-recorded ``POST /v1/listen`` (raw WAV body, options in the query).

    Every request sets ``mip_opt_out=true``: without it Deepgram keeps the audio
    and transcript to train its models, which the speakers' consent rules out.
    """

    key_name = "DEEPGRAM_API_KEY"

    def __init__(
        self,
        cfg: DeepgramConfig,
        api_key: SecretStr | None,
        keyterms: Sequence[str] = (),
        transport: httpx2.BaseTransport | None = None,
        retry: RetryPolicy | None = None,
    ) -> None:
        super().__init__(cfg.id, api_key, transport, retry)
        self.cfg = cfg
        self._keyterms = list(keyterms) if cfg.keyterms == "menu-words" else []
        if len(self._keyterms) > DEEPGRAM_KEYTERM_MAX:
            raise ValueError(f"{cfg.id}: more than {DEEPGRAM_KEYTERM_MAX} keyterms")
        tokens = deepgram_keyterm_tokens(self._keyterms)
        if tokens > DEEPGRAM_KEYTERM_TOKENS:
            # the API refuses every request with HTTP 400; fail before the first clip
            raise ValueError(
                f"{cfg.id}: {len(self._keyterms)} keyterms come to about {tokens} tokens, "
                f"over Deepgram's {DEEPGRAM_KEYTERM_TOKENS}; add words to keyterm_skip"
            )
        for term in self._keyterms:
            if any(ch in term for ch in ",;:\r\n"):
                # the API would take it as one literal term and silently boost nothing
                raise ValueError(f"keyterm {term!r} has a separator character")

    def _auth_headers(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Token {key}"}

    def params(self) -> list[tuple[str, str]]:
        params = [
            ("model", self.cfg.model),
            ("language", self.cfg.language),
            ("smart_format", "true"),
            ("mip_opt_out", "true"),
        ]
        params += [("language_hint", h) for h in self.cfg.language_hints]
        params += [("keyterm", t) for t in self._keyterms]
        return params

    def describe(self) -> Mapping[str, object]:
        return {
            "provider": "deepgram",
            "endpoint": DEEPGRAM_URL,
            "model": self.cfg.model,
            "language": self.cfg.language,
            "language_hints": self.cfg.language_hints,
            "keyterms": len(self._keyterms),
            "keyterm_mode": self.cfg.keyterms,
            "keyterm_skip": self.cfg.keyterm_skip,
            "smart_format": True,
            "mip_opt_out": True,
        }

    def transcribe(self, clip: Clip) -> str:
        body = self._post(
            DEEPGRAM_URL,
            clip,
            params=self.params(),
            content=clip.read(),
            headers={"Content-Type": "audio/wav"},
        )
        try:
            alt = body["results"]["channels"][0]["alternatives"][0]  # type: ignore[index]
        except (KeyError, IndexError, TypeError) as exc:
            raise EngineError(f"{self.id} {clip.utt_id}: response has no transcript") from exc
        if not isinstance(alt, dict):
            raise EngineError(f"{self.id} {clip.utt_id}: response has no transcript")
        return _text_field(alt, "transcript", self.id, clip)


class GroqEngine(_HttpEngine):
    """Groq Whisper, OpenAI-compatible ``POST /openai/v1/audio/transcriptions``.

    Requests are spaced to ``requests_per_minute`` (the free tier allows 20).
    """

    key_name = "GROQ_API_KEY"

    def __init__(
        self,
        cfg: GroqConfig,
        api_key: SecretStr | None,
        transport: httpx2.BaseTransport | None = None,
        retry: RetryPolicy | None = None,
        pacer: Pacer | None = None,
    ) -> None:
        super().__init__(cfg.id, api_key, transport, retry)
        self.cfg = cfg
        self._pacer = pacer or Pacer(cfg.requests_per_minute)

    def _auth_headers(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    def describe(self) -> Mapping[str, object]:
        return {
            "provider": "groq",
            "endpoint": GROQ_URL,
            "model": self.cfg.model,
            "language": self.cfg.language,
            "temperature": 0,
            "requests_per_minute": self.cfg.requests_per_minute,
        }

    def wait_turn(self) -> None:
        self._pacer.wait()

    def transcribe(self, clip: Clip) -> str:
        body = self._post(
            GROQ_URL,
            clip,
            files={"file": (clip.path.name, clip.read(), "audio/wav")},
            data={
                "model": self.cfg.model,
                "language": self.cfg.language,
                "response_format": "json",
                "temperature": "0",
            },
        )
        return _text_field(body, "text", self.id, clip)
