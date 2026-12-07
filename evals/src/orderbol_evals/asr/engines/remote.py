"""HTTP speech-to-text engines: OpenAI and Sarvam (multipart file upload).

Both are called over plain HTTPS with httpx2 rather than the vendors' SDKs: one
HTTP client for the whole repo, and tests fake the transport. Request fields
follow the providers' REST references (links in docs/DECISIONS.md).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import httpx2
from pydantic import SecretStr

from orderbol_evals.asr.config import OpenAIConfig, SarvamConfig
from orderbol_evals.asr.engines.base import Clip, EngineError, RetryPolicy, post_with_retries

OPENAI_URL = "https://api.openai.com/v1/audio/transcriptions"
SARVAM_URL = "https://api.sarvam.ai/speech-to-text"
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
        response = post_with_retries(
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
        response = post_with_retries(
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
