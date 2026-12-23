"""Transactional outbox relay: Postgres ``events_outbox`` -> Redis pub/sub + gateway.

Claims unpublished, due rows with ``FOR UPDATE SKIP LOCKED`` so concurrent relay
workers never double-claim the same row. Failed deliveries increment ``attempts``
and schedule ``next_attempt_at`` with capped exponential backoff; downstream
consumers are idempotent so at-least-once delivery is safe.

Run standalone with ``python -m orderbol_core.relay`` or inside core's lifespan
when ``OUTBOX_RELAY_ENABLED=true``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

import httpx2
import redis.asyncio as aioredis
from opentelemetry.trace import SpanKind
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from orderbol_core.db import create_engine
from orderbol_core.schema import events_outbox
from orderbol_core.settings import Settings
from pycommon.log import call_id_var, configure_logging
from pycommon.settings import secret_value
from pycommon.tracing import add_outbound_headers, configure_tracing, parent_context, span

log = logging.getLogger("orderbol.core.relay")

REDIS_CHANNEL = "orderbol:events"
DEFAULT_BATCH_SIZE = 20
DEFAULT_MAX_ATTEMPTS = 10
BASE_BACKOFF_S = 1.0
MAX_BACKOFF_S = 60.0
GATEWAY_TIMEOUT_S = 10.0

# Events delivered synchronously to gateway's /internal/events handler (WhatsApp + payments).
GATEWAY_EVENTS = frozenset({"order.placed", "order.contact_attached", "order.paid"})
# Events delivered HMAC-signed to n8n's order-status-notify webhook (P11).
N8N_EVENTS = frozenset({"order.status_changed"})


def sign_webhook_body(raw_body: bytes, secret: str) -> str:
    """Return ``sha256=<hex>`` HMAC-SHA256 signature over exact raw body bytes (I8)."""
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


@dataclass(frozen=True, slots=True)
class OutboxEvent:
    id: int
    aggregate_type: str
    aggregate_id: UUID
    event_type: str
    payload: dict[str, Any]
    created_at: datetime
    attempts: int
    traceparent: str | None = None
    call_id: str | None = None

    def envelope(self) -> dict[str, Any]:
        return {
            "event_id": self.id,
            "aggregate_type": self.aggregate_type,
            "aggregate_id": str(self.aggregate_id),
            "event_type": self.event_type,
            "payload": self.payload,
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class RelayBatchStats:
    claimed: int
    published: int
    failed: int


class RedisPublisher(Protocol):
    async def publish(self, channel: str, message: str) -> None: ...
    async def aclose(self) -> None: ...


class GatewaySink(Protocol):
    async def deliver(self, envelope: dict[str, Any]) -> None: ...
    async def aclose(self) -> None: ...


class N8nSink(Protocol):
    async def deliver(self, envelope: dict[str, Any]) -> None: ...
    async def aclose(self) -> None: ...


class HttpN8nSink:
    """Delivers HMAC-SHA256-signed outbox events to n8n's webhook (I8)."""

    def __init__(
        self,
        webhook_url: str,
        webhook_secret: str,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = webhook_url
        self._secret = webhook_secret
        self._client = httpx2.AsyncClient(timeout=GATEWAY_TIMEOUT_S, transport=transport)

    async def deliver(self, envelope: dict[str, Any]) -> None:
        raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sig = sign_webhook_body(raw, self._secret)
        resp = await self._client.post(
            self._url,
            content=raw,
            headers={
                "content-type": "application/json",
                "x-orderbol-signature": sig,
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"n8n webhook returned HTTP {resp.status_code}")

    async def aclose(self) -> None:
        await self._client.aclose()


class AsyncRedisPublisher:
    def __init__(self, redis_url: str) -> None:
        self._client: aioredis.Redis = aioredis.from_url(redis_url, decode_responses=True)

    async def publish(self, channel: str, message: str) -> None:
        await self._client.publish(channel, message)

    async def aclose(self) -> None:
        await self._client.aclose()


class HttpGatewaySink:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx2.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"authorization": f"Bearer {token}"},
            timeout=GATEWAY_TIMEOUT_S,
            transport=transport,
            event_hooks={"request": [add_outbound_headers]},
        )

    async def deliver(self, envelope: dict[str, Any]) -> None:
        resp = await self._client.post("/internal/events", json=envelope)
        if resp.status_code >= 400:
            raise RuntimeError(f"gateway /internal/events returned HTTP {resp.status_code}")

    async def aclose(self) -> None:
        await self._client.aclose()


def backoff_seconds(
    attempts: int, *, base_s: float = BASE_BACKOFF_S, max_s: float = MAX_BACKOFF_S
) -> float:
    """Capped exponential backoff: 1, 2, 4, 8, ..., max_s."""
    exponent = max(0, attempts - 1)
    return float(min(base_s * (2**exponent), max_s))


async def relay_once(
    engine: AsyncEngine,
    *,
    publisher: RedisPublisher | None,
    sink: GatewaySink | None,
    n8n_sink: N8nSink | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    now: datetime | None = None,
    base_backoff_s: float = BASE_BACKOFF_S,
    max_backoff_s: float = MAX_BACKOFF_S,
) -> RelayBatchStats:
    """Process one batch of due unpublished outbox rows inside a single lock scope."""
    current = now or datetime.now(UTC)
    published = 0
    failed = 0

    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                select(events_outbox)
                .where(
                    events_outbox.c.published_at.is_(None),
                    events_outbox.c.attempts < max_attempts,
                    or_(
                        events_outbox.c.next_attempt_at.is_(None),
                        events_outbox.c.next_attempt_at <= current,
                    ),
                )
                .order_by(events_outbox.c.id)
                .limit(batch_size)
                .with_for_update(skip_locked=True)
            )
        ).all()

        for row in rows:
            event = OutboxEvent(
                id=row.id,
                aggregate_type=row.aggregate_type,
                aggregate_id=row.aggregate_id,
                event_type=row.event_type,
                payload=dict(row.payload),
                created_at=row.created_at,
                attempts=row.attempts,
                traceparent=row.traceparent,
                call_id=row.call_id,
            )
            envelope = event.envelope()
            encoded = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
            next_attempts = event.attempts + 1
            call_id_var.set(event.call_id)
            try:
                # The request that made the event is long over; its trace goes on here.
                with span(
                    f"deliver {event.event_type}",
                    {"event_id": event.id, "attempt": next_attempts},
                    kind=SpanKind.PRODUCER,
                    context=parent_context(event.traceparent),
                ):
                    if publisher is not None:
                        await publisher.publish(REDIS_CHANNEL, encoded)
                    if sink is not None and event.event_type in GATEWAY_EVENTS:
                        await sink.deliver(envelope)
                    if n8n_sink is not None and event.event_type in N8N_EVENTS:
                        await n8n_sink.deliver(envelope)
            except Exception as exc:
                delay = backoff_seconds(next_attempts, base_s=base_backoff_s, max_s=max_backoff_s)
                retry_at = current + timedelta(seconds=delay)
                await conn.execute(
                    update(events_outbox)
                    .where(events_outbox.c.id == event.id)
                    .values(
                        attempts=next_attempts,
                        next_attempt_at=retry_at,
                        last_error=f"{type(exc).__name__}: {exc}"[:500],
                    )
                )
                failed += 1
                log.warning(
                    "outbox delivery failed; scheduled retry",
                    extra={
                        "event_id": event.id,
                        "event_type": event.event_type,
                        "attempts": next_attempts,
                        "retry_in_s": delay,
                    },
                )
            else:
                await conn.execute(
                    update(events_outbox)
                    .where(events_outbox.c.id == event.id)
                    .values(
                        published_at=current,
                        attempts=next_attempts,
                        next_attempt_at=None,
                        last_error=None,
                    )
                )
                published += 1

    return RelayBatchStats(claimed=len(rows), published=published, failed=failed)


class OutboxRelay:
    """Background polling loop around ``relay_once``."""

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        publisher: RedisPublisher | None,
        sink: GatewaySink | None,
        n8n_sink: N8nSink | None = None,
        poll_interval_s: float = 0.5,
    ) -> None:
        self._engine = engine
        self._publisher = publisher
        self._sink = sink
        self._n8n_sink = n8n_sink
        self._poll_interval_s = poll_interval_s
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._publisher is not None:
            await self._publisher.aclose()
        if self._sink is not None:
            await self._sink.aclose()
        if self._n8n_sink is not None:
            await self._n8n_sink.aclose()

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                stats = await relay_once(
                    self._engine,
                    publisher=self._publisher,
                    sink=self._sink,
                    n8n_sink=self._n8n_sink,
                )
                # Drain immediately when a full batch was found; otherwise pause.
                if stats.claimed >= DEFAULT_BATCH_SIZE and stats.failed == 0:
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("outbox relay tick failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll_interval_s)


async def _main() -> None:
    settings = Settings()
    configure_logging("core-relay", settings.log_level)
    configure_tracing("core-relay", settings)
    engine = create_engine(settings.database_url)
    publisher = AsyncRedisPublisher(settings.redis_url)
    token = secret_value(settings.internal_token_core)
    sink = HttpGatewaySink(settings.gateway_url, token) if token else None
    n8n_secret = secret_value(settings.n8n_webhook_secret)
    n8n_sink = (
        HttpN8nSink(settings.n8n_order_status_webhook_url, n8n_secret)
        if settings.n8n_order_status_webhook_url and n8n_secret
        else None
    )
    relay = OutboxRelay(
        engine,
        publisher=publisher,
        sink=sink,
        n8n_sink=n8n_sink,
        poll_interval_s=settings.outbox_poll_ms / 1000.0,
    )
    relay.start()
    try:
        await asyncio.Event().wait()
    finally:
        await relay.stop()
        await engine.dispose()


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(_main())
