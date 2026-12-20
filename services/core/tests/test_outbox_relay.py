"""Outbox relay: Postgres -> Redis pub/sub + gateway, with retry, backoff and SKIP LOCKED."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import uuid
from typing import Any

import pytest
import redis.asyncio as aioredis
from core_testkit import fetch_all
from sqlalchemy import select

from orderbol_core.db import create_engine
from orderbol_core.relay import (
    REDIS_CHANNEL,
    AsyncRedisPublisher,
    backoff_seconds,
    relay_once,
)
from orderbol_core.schema import events_outbox
from orderbol_core.store.outbox import emit


class FakePublisher:
    def __init__(self, *, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.published: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, channel: str, message: str) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("redis temporarily down")
        self.published.append((channel, json.loads(message)))

    async def aclose(self) -> None:
        pass


class FakeSink:
    def __init__(self, *, fail_times: int = 0, delay_s: float = 0.0) -> None:
        self.fail_times = fail_times
        self.delay_s = delay_s
        self.delivered: list[dict[str, Any]] = []

    async def deliver(self, envelope: dict[str, Any]) -> None:
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("gateway 503")
        self.delivered.append(envelope)

    async def aclose(self) -> None:
        pass


def test_backoff_seconds_grows_exponentially_and_caps() -> None:
    assert backoff_seconds(1, base_s=1.0, max_s=10.0) == 1.0
    assert backoff_seconds(2, base_s=1.0, max_s=10.0) == 2.0
    assert backoff_seconds(3, base_s=1.0, max_s=10.0) == 4.0
    assert backoff_seconds(4, base_s=1.0, max_s=10.0) == 8.0
    assert backoff_seconds(5, base_s=1.0, max_s=10.0) == 10.0


@pytest.mark.pg
async def test_relay_retries_with_backoff_and_marks_published_on_recovery(db: str) -> None:
    engine = create_engine(db)
    order_id = uuid.uuid4()
    try:
        async with engine.begin() as conn:
            await emit(
                conn,
                aggregate_type="order",
                aggregate_id=order_id,
                event_type="order.placed",
                payload={"order_id": order_id, "number": "CC-261221-001", "total_paise": 52500},
            )

        pub = FakePublisher()
        sink = FakeSink(fail_times=2)
        t0 = dt.datetime(2026, 12, 21, 12, 0, 0, tzinfo=dt.UTC)

        # Attempt 1 fails -> scheduled 1s later.
        s1 = await relay_once(engine, publisher=pub, sink=sink, now=t0, base_backoff_s=1.0)
        assert (s1.claimed, s1.published, s1.failed) == (1, 0, 1)

        # 0.5s later: not due yet -> claimed=0.
        s_early = await relay_once(
            engine, publisher=pub, sink=sink, now=t0 + dt.timedelta(milliseconds=500)
        )
        assert s_early.claimed == 0

        # 1.0s later: attempt 2 fails -> scheduled 2s later.
        s2 = await relay_once(
            engine, publisher=pub, sink=sink, now=t0 + dt.timedelta(seconds=1), base_backoff_s=1.0
        )
        assert (s2.claimed, s2.published, s2.failed) == (1, 0, 1)

        # 2.5s after t0 (1.5s after attempt 2): still in backoff.
        s_early2 = await relay_once(
            engine, publisher=pub, sink=sink, now=t0 + dt.timedelta(seconds=2, milliseconds=500)
        )
        assert s_early2.claimed == 0

        # 3.0s after t0 (2.0s after attempt 2): succeeds!
        s3 = await relay_once(
            engine, publisher=pub, sink=sink, now=t0 + dt.timedelta(seconds=3), base_backoff_s=1.0
        )
        assert (s3.claimed, s3.published, s3.failed) == (1, 1, 0)
        assert len(sink.delivered) == 1
        assert sink.delivered[0]["event_type"] == "order.placed"

        # Subsequent tick sees nothing unpublished.
        s4 = await relay_once(engine, publisher=pub, sink=sink, now=t0 + dt.timedelta(seconds=10))
        assert s4.claimed == 0

        rows = await fetch_all(db, select(events_outbox))
        assert rows[0].published_at is not None
        assert rows[0].attempts == 3
        assert rows[0].last_error is None
    finally:
        await engine.dispose()


@pytest.mark.pg
async def test_concurrent_relays_do_not_double_deliver(db: str) -> None:
    engine = create_engine(db)
    try:
        async with engine.begin() as conn:
            for i in range(6):
                oid = uuid.uuid4()
                await emit(
                    conn,
                    aggregate_type="order",
                    aggregate_id=oid,
                    event_type="order.placed",
                    payload={"order_id": oid, "number": f"CC-261221-{i:03d}"},
                )

        pub = FakePublisher()
        sink = FakeSink(delay_s=0.05)
        results = await asyncio.gather(
            relay_once(engine, publisher=pub, sink=sink, batch_size=3),
            relay_once(engine, publisher=pub, sink=sink, batch_size=3),
        )
        assert sum(r.published for r in results) == 6
        event_ids = [e["event_id"] for e in sink.delivered]
        assert len(event_ids) == 6
        assert len(set(event_ids)) == 6
    finally:
        await engine.dispose()


@pytest.mark.pg
async def test_relay_publishes_to_real_redis(db: str) -> None:
    redis_url = os.environ.get("REDIS_URL") or "redis://127.0.0.1:46379/0"
    client: aioredis.Redis = aioredis.from_url(redis_url, decode_responses=True)
    try:
        await client.ping()

        pubsub = client.pubsub()
        await pubsub.subscribe(REDIS_CHANNEL)
        # Drain the subscribe acknowledgement message.
        await asyncio.wait_for(pubsub.get_message(timeout=1.0), timeout=2.0)

        engine = create_engine(db)
        publisher = AsyncRedisPublisher(redis_url)
        try:
            oid = uuid.uuid4()
            async with engine.begin() as conn:
                await emit(
                    conn,
                    aggregate_type="order",
                    aggregate_id=oid,
                    event_type="order.paid",
                    payload={"order_id": oid, "number": "CC-261221-099", "total_paise": 30000},
                )
            stats = await relay_once(engine, publisher=publisher, sink=None)
            assert stats.published == 1

            msg = None
            for _ in range(10):
                candidate = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
                if candidate and candidate.get("type") == "message":
                    msg = candidate
                    break
            assert msg is not None
            envelope = json.loads(str(msg["data"]))
            assert envelope["event_type"] == "order.paid"
            assert envelope["payload"]["number"] == "CC-261221-099"
        finally:
            await publisher.aclose()
            await engine.dispose()
            await pubsub.unsubscribe(REDIS_CHANNEL)
            await pubsub.aclose()
    finally:
        await client.aclose()
