"""Core rules for the P11 n8n automations: the daily report and event deduplication.

They live here, in Postgres, so n8n stays a thin scheduler with no untested logic.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import Date, cast, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.schema import (
    calls,
    order_lines,
    orders,
    processed_webhooks,
)
from orderbol_core.store.calls import CallRow, latency_summary
from orderbol_core.store.menu import Restaurant


@dataclass(frozen=True, slots=True)
class TopItemSummary:
    name_en: str
    qty: int
    revenue_paise: int


@dataclass(frozen=True, slots=True)
class DailyReport:
    business_date: date
    orders_count: int
    by_status: dict[str, int]
    paid_orders: int
    cancelled_orders: int
    test_revenue_paise: int
    gross_orders_paise: int
    calls_count: int
    calls_by_outcome: dict[str, int]
    top_items: tuple[TopItemSummary, ...]
    latency_ms: dict[str, dict[str, float | int | None]]


async def daily_report(
    conn: AsyncConnection,
    restaurant: Restaurant,
    *,
    report_date: date | None = None,
) -> DailyReport:
    """Aggregate one business day's orders, test-mode revenue, calls and top items."""
    target_date: date = (
        report_date
        if report_date is not None
        else (
            await conn.execute(select(cast(func.timezone(restaurant.timezone, func.now()), Date)))
        ).scalar_one()
    )

    order_rows = (
        await conn.execute(
            select(
                orders.c.id,
                orders.c.status,
                orders.c.payment_status,
                orders.c.total_paise,
            ).where(
                orders.c.restaurant_id == restaurant.id,
                orders.c.business_date == target_date,
            )
        )
    ).all()

    by_status: dict[str, int] = {}
    paid_orders = 0
    cancelled_orders = 0
    test_revenue = 0
    gross_orders = 0
    non_cancelled_ids: list[UUID] = []
    for row in order_rows:
        by_status[row.status] = by_status.get(row.status, 0) + 1
        if row.status == "cancelled":
            cancelled_orders += 1
        else:
            gross_orders += int(row.total_paise)
            non_cancelled_ids.append(row.id)
        if row.payment_status == "paid":
            paid_orders += 1
            test_revenue += int(row.total_paise)

    top_items: list[TopItemSummary] = []
    if non_cancelled_ids:
        item_rows = (
            await conn.execute(
                select(
                    order_lines.c.name_en,
                    func.sum(order_lines.c.qty).label("qty"),
                    func.sum(order_lines.c.line_total_paise).label("revenue_paise"),
                )
                .where(order_lines.c.order_id.in_(non_cancelled_ids))
                .group_by(order_lines.c.name_en)
                .order_by(func.sum(order_lines.c.qty).desc(), order_lines.c.name_en.asc())
                .limit(5)
            )
        ).all()
        top_items = [
            TopItemSummary(
                name_en=r.name_en,
                qty=int(r.qty),
                revenue_paise=int(r.revenue_paise),
            )
            for r in item_rows
        ]

    call_rows = (
        await conn.execute(
            select(
                calls.c.id,
                calls.c.pipeline,
                calls.c.channel,
                calls.c.started_at,
                calls.c.ended_at,
                calls.c.consent_played,
                calls.c.outcome,
                calls.c.cart_id,
                calls.c.recording_path,
                calls.c.latency_marks,
                calls.c.cost_estimate_paise,
                calls.c.script_id,
                calls.c.line,
            ).where(
                calls.c.restaurant_id == restaurant.id,
                cast(func.timezone(restaurant.timezone, calls.c.started_at), Date) == target_date,
            )
        )
    ).all()

    outcome_counts: Counter[str] = Counter()
    wrapped_calls: list[CallRow] = []
    for c in call_rows:
        outcome_counts[c.outcome or "open"] += 1
        wrapped_calls.append(
            CallRow(
                id=c.id,
                pipeline=c.pipeline,
                channel=c.channel,
                table_number=None,
                started_at=c.started_at,
                ended_at=c.ended_at,
                consent_played=bool(c.consent_played),
                outcome=c.outcome,
                cart_id=c.cart_id,
                recording_path=c.recording_path,
                latency_marks=list(c.latency_marks),
                turns=0,
                cost_estimate_paise=c.cost_estimate_paise,
                script_id=c.script_id,
                line=c.line,
            )
        )

    return DailyReport(
        business_date=target_date,
        orders_count=len(order_rows),
        by_status=by_status,
        paid_orders=paid_orders,
        cancelled_orders=cancelled_orders,
        test_revenue_paise=test_revenue,
        gross_orders_paise=gross_orders,
        calls_count=len(call_rows),
        calls_by_outcome=dict(outcome_counts),
        top_items=tuple(top_items),
        latency_ms=latency_summary(wrapped_calls),
    )


async def dedupe_n8n_event(conn: AsyncConnection, *, event_id: str) -> bool:
    """Record an n8n trigger event_id in ``processed_webhooks``. Returns True if duplicate."""
    row: Any = (
        await conn.execute(
            pg_insert(processed_webhooks)
            .values(source="n8n", event_id=event_id)
            .on_conflict_do_nothing(index_elements=["source", "event_id"])
            .returning(processed_webhooks.c.id)
        )
    ).first()
    return row is None
