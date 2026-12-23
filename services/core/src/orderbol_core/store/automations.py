"""Core business rules for P11 n8n automations (daily reports, abandoned-cart
eligibility & consent checks, and idempotent event deduplication).

All eligibility, pricing, consent and dedupe rules live here in Postgres so n8n
stays a thin scheduler/orchestrator with zero untested business logic.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Date, cast, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.domain.phone import PhoneCipher, mask_phone
from orderbol_core.errors import NotFoundError
from orderbol_core.schema import (
    calls,
    cart_lines,
    carts,
    guest_contacts,
    order_lines,
    orders,
    processed_webhooks,
    tables,
)
from orderbol_core.store.calls import CallRow, latency_summary
from orderbol_core.store.carts import get_cart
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


@dataclass(frozen=True, slots=True)
class AbandonedCartCandidate:
    cart_id: UUID
    channel: str
    table_number: int | None
    item_count: int
    total_paise: int
    updated_at: datetime
    masked_phone: str


async def list_abandoned_carts(
    conn: AsyncConnection,
    cipher: PhoneCipher,
    restaurant: Restaurant,
    *,
    min_age_minutes: int = 20,
    limit: int = 50,
    now: datetime | None = None,
) -> list[AbandonedCartCandidate]:
    """Return open carts abandoned >= min_age_minutes with recorded WhatsApp consent,
    at least one item, no order placed, and not yet nudged (I7)."""
    cutoff = (now or datetime.now(UTC)) - timedelta(minutes=min_age_minutes)
    has_lines = exists(select(cart_lines.c.id).where(cart_lines.c.cart_id == carts.c.id))
    has_order = exists(select(orders.c.id).where(orders.c.cart_id == carts.c.id))

    rows = (
        await conn.execute(
            select(
                carts.c.id,
                carts.c.channel,
                carts.c.updated_at,
                tables.c.number.label("table_number"),
                guest_contacts.c.phone_encrypted,
            )
            .join(guest_contacts, guest_contacts.c.phone_hash == carts.c.phone_hash)
            .outerjoin(tables, tables.c.id == carts.c.table_id)
            .where(
                carts.c.restaurant_id == restaurant.id,
                carts.c.status == "open",
                carts.c.abandoned_nudged_at.is_(None),
                carts.c.updated_at <= cutoff,
                guest_contacts.c.whatsapp_consent.is_(True),
                guest_contacts.c.phone_encrypted.is_not(None),
                has_lines,
                ~has_order,
            )
            .order_by(carts.c.updated_at.asc(), carts.c.id.asc())
            .limit(limit)
        )
    ).all()

    out: list[AbandonedCartCandidate] = []
    for r in rows:
        cart = await get_cart(conn, r.id)
        item_count = sum(line.qty for line in cart.lines)
        if item_count <= 0:
            continue
        digits = cipher.decrypt(r.phone_encrypted)
        out.append(
            AbandonedCartCandidate(
                cart_id=r.id,
                channel=r.channel,
                table_number=r.table_number,
                item_count=item_count,
                total_paise=cart.totals.total_paise,
                updated_at=r.updated_at,
                masked_phone=mask_phone(digits),
            )
        )
    return out


@dataclass(frozen=True, slots=True)
class NudgeClaimResult:
    claimed: bool
    reason: str
    phone: str | None = None
    masked_phone: str | None = None
    item_count: int = 0
    total_paise: int = 0
    channel: str | None = None
    table_number: int | None = None


async def claim_abandoned_cart_nudge(
    conn: AsyncConnection,
    cipher: PhoneCipher,
    cart_id: UUID,
    *,
    event_id: str,
) -> NudgeClaimResult:
    """Atomically dedupe ``event_id``, verify consent + eligibility under a cart row lock,
    and stamp ``abandoned_nudged_at`` so a cart is nudged at most once (I7, I8)."""
    inserted = (
        await conn.execute(
            pg_insert(processed_webhooks)
            .values(source="n8n", event_id=event_id)
            .on_conflict_do_nothing(index_elements=["source", "event_id"])
            .returning(processed_webhooks.c.id)
        )
    ).first()
    if inserted is None:
        return NudgeClaimResult(claimed=False, reason="duplicate")

    cart_row = (
        await conn.execute(select(carts).where(carts.c.id == cart_id).with_for_update())
    ).first()
    if cart_row is None:
        raise NotFoundError("CART_NOT_FOUND", "no such cart", {"cart_id": str(cart_id)})

    if cart_row.abandoned_nudged_at is not None:
        return NudgeClaimResult(claimed=False, reason="already_nudged")
    if cart_row.status != "open":
        return NudgeClaimResult(claimed=False, reason="cart_not_open")

    order_exists = (
        await conn.execute(select(orders.c.id).where(orders.c.cart_id == cart_id).limit(1))
    ).first()
    if order_exists is not None:
        return NudgeClaimResult(claimed=False, reason="already_ordered")

    if not cart_row.phone_hash:
        return NudgeClaimResult(claimed=False, reason="no_consent")

    contact = (
        await conn.execute(
            select(
                guest_contacts.c.whatsapp_consent,
                guest_contacts.c.phone_encrypted,
            ).where(guest_contacts.c.phone_hash == cart_row.phone_hash)
        )
    ).first()
    if contact is None or not contact.whatsapp_consent or not contact.phone_encrypted:
        return NudgeClaimResult(claimed=False, reason="no_consent")

    cart = await get_cart(conn, cart_id)
    item_count = sum(line.qty for line in cart.lines)
    if item_count <= 0:
        return NudgeClaimResult(claimed=False, reason="empty_cart")

    await conn.execute(
        update(carts)
        .where(carts.c.id == cart_id)
        .values(abandoned_nudged_at=func.now(), updated_at=func.now())
    )
    phone = cipher.decrypt(contact.phone_encrypted)
    return NudgeClaimResult(
        claimed=True,
        reason="claimed",
        phone=phone,
        masked_phone=mask_phone(phone),
        item_count=item_count,
        total_paise=cart.totals.total_paise,
        channel=cart.channel,
        table_number=cart.table_number,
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
