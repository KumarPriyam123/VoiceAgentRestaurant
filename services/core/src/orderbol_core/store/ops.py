"""Is the service healthy, and is it spending too much? (P12)

The rules live here, not in n8n: n8n only asks every few minutes and passes on what it
gets. Each alert has an id that names its period, and the gateway sends an id once, so an
alert that stays true is one message per hour (or, for the day's spend, per day).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.schema import calls
from orderbol_core.store.calls import nearest_rank, stage_durations
from orderbol_core.store.menu import Restaurant

MIN_CALLS = 5  # fewer calls or turns than this say nothing about a rate or a percentile
MIN_TURNS = 10
# A call still open after this long never reported its end: the voice service died.
LOST_AFTER = dt.timedelta(minutes=70)


@dataclass(frozen=True, slots=True)
class AlertLimits:
    window: dt.timedelta
    error_rate: float
    voice_p95_ms: int
    daily_spend_paise: int


@dataclass(frozen=True, slots=True)
class Alert:
    code: str
    event_id: str
    text: str


@dataclass(frozen=True, slots=True)
class OpsReport:
    window_minutes: int
    calls: int
    failed_calls: int
    turns: int
    voice_p95_ms: float | None
    spend_today_paise: int
    unpriced_calls_today: int
    alerts: tuple[Alert, ...]


async def spend_today(conn: AsyncConnection, restaurant: Restaurant) -> tuple[int, int]:
    """Estimated paise spent on today's ended calls, and how many of them have no
    estimate (some price was not known), so that the sum is not mistaken for all of it."""
    local_day = cast(func.timezone(restaurant.timezone, calls.c.started_at), Date)
    today = cast(func.timezone(restaurant.timezone, func.now()), Date)
    row = (
        await conn.execute(
            select(
                func.coalesce(func.sum(calls.c.cost_estimate_paise), 0).label("paise"),
                func.count().filter(calls.c.cost_estimate_paise.is_(None)).label("unpriced"),
            ).where(
                calls.c.restaurant_id == restaurant.id,
                calls.c.ended_at.is_not(None),
                local_day == today,
            )
        )
    ).one()
    return int(row.paise), int(row.unpriced)


def _rupees(paise: int) -> str:
    return f"₹{paise // 100}.{paise % 100:02d}"


async def ops_report(
    conn: AsyncConnection, restaurant: Restaurant, limits: AlertLimits
) -> OpsReport:
    now: dt.datetime = (await conn.execute(select(func.now()))).scalar_one()
    rows: list[Any] = list(
        (
            await conn.execute(
                select(
                    calls.c.outcome, calls.c.started_at, calls.c.ended_at, calls.c.latency_marks
                ).where(
                    calls.c.restaurant_id == restaurant.id,
                    # Lost calls are noticed LOST_AFTER they started, not at their end.
                    func.coalesce(calls.c.ended_at, calls.c.started_at + LOST_AFTER)
                    > now - limits.window,
                    func.coalesce(calls.c.ended_at, calls.c.started_at + LOST_AFTER) <= now,
                )
            )
        ).all()
    )
    failed = sum(1 for r in rows if r.ended_at is None or r.outcome == "error")
    waits = [
        ms
        for r in rows
        for marks in r.latency_marks
        if (ms := stage_durations(marks).get("first_audio_played_ms")) is not None
    ]
    p95 = nearest_rank(waits, 0.95)
    spent, unpriced = await spend_today(conn, restaurant)

    minutes = int(limits.window.total_seconds() // 60)
    hour = f"{now.astimezone(dt.UTC):%Y-%m-%dT%H}"
    day = f"{now.astimezone(ZoneInfo(restaurant.timezone)):%Y-%m-%d}"
    alerts: list[Alert] = []
    if len(rows) >= MIN_CALLS and failed / len(rows) > limits.error_rate:
        alerts.append(
            Alert(
                "call_errors",
                f"ops:call_errors:{hour}",
                f"{failed} of {len(rows)} calls failed in the last {minutes} minutes "
                f"(limit {limits.error_rate:.0%}).",
            )
        )
    if len(waits) >= MIN_TURNS and p95 is not None and p95 > limits.voice_p95_ms:
        alerts.append(
            Alert(
                "voice_latency",
                f"ops:voice_latency:{hour}",
                f"Guests wait up to {p95 / 1000:.1f} s for an answer (p95 of {len(waits)} turns "
                f"in the last {minutes} minutes; limit {limits.voice_p95_ms / 1000:.1f} s).",
            )
        )
    if spent > limits.daily_spend_paise:
        more = f" {unpriced} more calls have no cost estimate." if unpriced else ""
        alerts.append(
            Alert(
                "daily_spend",
                f"ops:daily_spend:{day}",
                f"Today's calls cost about {_rupees(spent)} "
                f"(limit {_rupees(limits.daily_spend_paise)}).{more}",
            )
        )
    return OpsReport(
        window_minutes=minutes,
        calls=len(rows),
        failed_calls=failed,
        turns=len(waits),
        voice_p95_ms=p95,
        spend_today_paise=spent,
        unpriced_calls_today=unpriced,
        alerts=tuple(alerts),
    )
