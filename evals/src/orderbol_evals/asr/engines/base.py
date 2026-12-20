"""Speech-to-text engine interface used by the ASR eval.

Engines are synchronous: the eval sends one clip at a time and times each call
(time to final transcript), so a measured latency is never queueing behind
another request. Streaming integration is a later phase (P06).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import httpx2

RETRY_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})


class EngineError(RuntimeError):
    """A transcription failed (after retries). The message never holds secrets."""

    def __init__(self, message: str, *, retries: int = 0) -> None:
        super().__init__(message)
        self.retries = retries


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


@dataclass(frozen=True)
class CallStats:
    """How one provider call went: attempts made, and the round trip of the last one."""

    attempts: int
    request_ms: float


@runtime_checkable
class Retrying(Protocol):
    """An engine that retries transient provider failures inside ``transcribe()``.

    ``last_call`` describes its last successful call. The runner takes latency
    from the attempt that succeeded, so failed attempts and backoff or
    Retry-After waits (mostly the eval's own pace hitting a provider limit)
    never count as latency; they are counted as retries instead.
    """

    last_call: CallStats | None


@runtime_checkable
class Paced(Protocol):
    """An engine whose provider limits requests per minute.

    The runner calls ``wait_turn()`` before it starts the clock, so time spent
    waiting for the rate limit never counts as latency.
    """

    def wait_turn(self) -> None: ...


class Pacer:
    """Spaces calls at least ``60 / per_minute`` seconds apart."""

    def __init__(
        self,
        per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if per_minute < 1:
            raise ValueError("per_minute must be at least 1")
        self.interval_s = 60.0 / per_minute
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        now = self._clock()
        if self._last is not None:
            gap = self._last + self.interval_s - now
            if gap > 0:
                self._sleep(gap)
                now = self._clock()
        self._last = now


@dataclass
class RetryPolicy:
    attempts: int = 4
    base_delay_s: float = 1.0
    max_delay_s: float = 20.0
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.perf_counter


def post_with_retries(
    client: httpx2.Client,
    url: str,
    *,
    retry: RetryPolicy,
    what: str,
    files: Mapping[str, tuple[str, bytes, str]] | None = None,
    data: Mapping[str, str | list[str]] | None = None,
    json: object | None = None,
    params: Sequence[tuple[str, str]] | None = None,
    content: bytes | None = None,
    headers: Mapping[str, str] | None = None,
) -> tuple[httpx2.Response, CallStats]:
    """POST, retrying transient failures with exponential backoff (honours Retry-After).

    Returns the response and the call's stats: attempts made, and the round trip
    of the attempt that succeeded (failed attempts and waits left out).
    ``params`` is a list of pairs so a query key can repeat (``keyterm=a&keyterm=b``).
    """
    last = ""
    attempts_made = 0
    for attempt in range(1, retry.attempts + 1):
        attempts_made = attempt
        retry_after: str | None = None
        started = retry.clock()
        try:
            response = client.post(
                url,
                files=files,
                data=data,
                json=json,
                params=list(params) if params is not None else None,
                content=content,
                headers=headers,
            )
        except httpx2.TransportError as exc:
            last = type(exc).__name__
        else:
            if response.status_code < 400:
                request_ms = round((retry.clock() - started) * 1000, 1)
                return response, CallStats(attempt, request_ms)
            last = f"HTTP {response.status_code}: {_error_text(response)}"
            if response.status_code not in RETRY_STATUS:
                break
            retry_after = response.headers.get("retry-after")
        if attempt < retry.attempts:
            retry.sleep(_delay(retry, attempt, retry_after))
    raise EngineError(f"{what} failed: {last}", retries=max(0, attempts_made - 1))


def _delay(retry: RetryPolicy, attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            seconds = float(retry_after)
        except ValueError:
            pass
        else:
            if math.isfinite(seconds) and seconds >= 0:
                return min(seconds, retry.max_delay_s)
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
        detail = body.get("detail")
        if isinstance(detail, dict):
            return str(detail.get("message") or detail.get("status") or detail)[:200]
        if detail:
            return str(detail)[:200]
        if body.get("err_msg"):
            return str(body["err_msg"])[:200]
    return str(body)[:200]
