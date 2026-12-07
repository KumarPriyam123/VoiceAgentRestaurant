"""Speech-to-text engine interface used by the ASR eval.

Engines are synchronous: the eval sends one clip at a time and times each call
(time to final transcript), so a measured latency is never queueing behind
another request. Streaming integration is a later phase (P06).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx2

RETRY_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})


class EngineError(RuntimeError):
    """A transcription failed (after retries). The message never holds secrets."""


@dataclass(frozen=True)
class Clip:
    utt_id: str
    path: Path
    duration_ms: int

    def read(self) -> bytes:
        return self.path.read_bytes()


class SttEngine(Protocol):
    id: str

    def describe(self) -> Mapping[str, object]:
        """Model ids, versions and parameters, copied into the results file."""
        ...

    def warm_up(self) -> None:
        """Load models or check credentials before timing starts."""
        ...

    def transcribe(self, clip: Clip) -> str: ...

    def close(self) -> None: ...


@dataclass
class RetryPolicy:
    attempts: int = 4
    base_delay_s: float = 1.0
    max_delay_s: float = 20.0
    sleep: Callable[[float], None] = time.sleep


def post_with_retries(
    client: httpx2.Client,
    url: str,
    *,
    retry: RetryPolicy,
    what: str,
    files: Mapping[str, tuple[str, bytes, str]] | None = None,
    data: Mapping[str, str | list[str]] | None = None,
    json: object | None = None,
) -> httpx2.Response:
    """POST, retrying transient failures with exponential backoff (honours Retry-After)."""
    last = ""
    for attempt in range(1, retry.attempts + 1):
        retry_after: str | None = None
        try:
            response = client.post(url, files=files, data=data, json=json)
        except httpx2.TransportError as exc:
            last = type(exc).__name__
        else:
            if response.status_code < 400:
                return response
            last = f"HTTP {response.status_code}: {_error_text(response)}"
            if response.status_code not in RETRY_STATUS:
                break
            retry_after = response.headers.get("retry-after")
        if attempt < retry.attempts:
            retry.sleep(_delay(retry, attempt, retry_after))
    raise EngineError(f"{what} failed: {last}")


def _delay(retry: RetryPolicy, attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return min(float(retry_after), retry.max_delay_s)
        except ValueError:
            pass
    return float(min(retry.base_delay_s * 2.0 ** (attempt - 1), retry.max_delay_s))


def _error_text(response: httpx2.Response) -> str:
    """A short error description from a provider error body (never request data)."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or err)[:200]
        if err:
            return str(err)[:200]
        if "detail" in body:
            return str(body["detail"])[:200]
    return str(body)[:200]
