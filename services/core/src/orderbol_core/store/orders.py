"""Order placement and lifecycle.

``place_order`` (I3, I4) succeeds only for an open cart at the confirmed version
with a valid confirmation token whose total still matches the menu. Duplicate
requests are safe:

* same idempotency key, same cart: every request gets the one order (200 replay);
* same key, another cart: 409 ``IDEMPOTENCY_KEY_REUSED``;
* different keys on the same cart version: the first wins, the rest get 409.

Parallel requests on one cart serialise on the cart row lock and re-check the
key after acquiring it. The unique index on ``idempotency_key`` covers the one
race the lock cannot (the same key used on two carts at once).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Date, Row, cast, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from orderbol_core.domain.confirmation import ConfirmationSigner, TokenError
from orderbol_core.domain.orders import TRANSITIONS, can_transition, order_number
from orderbol_core.domain.phone import PhoneCipher
from orderbol_core.domain.pricing import Totals
from orderbol_core.errors import ConflictError, NotFoundError
from orderbol_core.schema import (
    carts,
    guest_contacts,
    order_counters,
    order_lines,
    orders,
    processed_webhooks,
    tables,
)
from orderbol_core.store.carts import get_cart, lock_cart, unavailable_details
from orderbol_core.store.outbox import emit

IDEMPOTENCY_CONSTRAINT = "uq_orders_idempotency_key"


@dataclass(frozen=True, slots=True)
class OrderLineView:
    item_id: UUID
    position: int
    name_en: str
    name_hi: str
    qty: int
    unit_price_paise: int
    options: tuple[dict[str, Any], ...]
    line_total_paise: int


@dataclass(frozen=True, slots=True)
class OrderView:
    id: UUID
    cart_id: UUID
    number: str
    status: str
    payment_status: str
    channel: str
    table_number: int | None
    note: str | None
    lines: tuple[OrderLineView, ...]
    totals: Totals
    version: int
    created_at: datetime
    updated_at: datetime


async def get_order(conn: AsyncConnection, order_id: UUID) -> OrderView:
    row = (
        await conn.execute(
            select(orders, tables.c.number.label("table_number"))
            .outerjoin(tables, tables.c.id == orders.c.table_id)
            .where(orders.c.id == order_id)
        )
    ).first()
    if row is None:
        raise NotFoundError("ORDER_NOT_FOUND", "no such order", {"order_id": str(order_id)})
    lines = await conn.execute(
        select(order_lines)
        .where(order_lines.c.order_id == order_id)
        .order_by(order_lines.c.position)
    )
    return OrderView(
        id=row.id,
        cart_id=row.cart_id,
        number=row.number,
        status=row.status,
        payment_status=row.payment_status,
        channel=row.channel,
        table_number=row.table_number,
        note=row.note,
        lines=tuple(
            OrderLineView(
                item_id=line.item_id,
                position=line.position,
                name_en=line.name_en,
                name_hi=line.name_hi,
                qty=line.qty,
                unit_price_paise=line.unit_price_paise,
                options=tuple(line.options),
                line_total_paise=line.line_total_paise,
            )
            for line in lines
        ),
        totals=Totals(
            subtotal_paise=row.subtotal_paise,
            packaging_paise=row.packaging_paise,
            tax_paise=row.tax_paise,
            total_paise=row.total_paise,
            tax_rate_bps=row.tax_rate_bps,
        ),
        version=row.version,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def list_orders(
    conn: AsyncConnection,
    restaurant_id: UUID,
    restaurant_tz: str,
    *,
    statuses: tuple[str, ...] | None = None,
    since: datetime | None = None,
    today_only: bool = False,
    limit: int = 200,
) -> list[OrderView]:
    """List orders for staff console / kitchen board and SSE reconnect resyncs."""
    query = (
        select(orders, tables.c.number.label("table_number"))
        .outerjoin(tables, tables.c.id == orders.c.table_id)
        .where(orders.c.restaurant_id == restaurant_id)
    )
    if statuses:
        query = query.where(orders.c.status.in_(statuses))
    if since is not None:
        query = query.where(orders.c.updated_at >= since)
    if today_only:
        today = cast(func.timezone(restaurant_tz, func.now()), Date)
        query = query.where(orders.c.business_date == today)
    if since is not None:
        query = query.order_by(orders.c.updated_at.asc(), orders.c.id.asc())
    else:
        query = query.order_by(orders.c.created_at.desc(), orders.c.id.desc())
    order_rows = (await conn.execute(query.limit(limit))).all()
    if not order_rows:
        return []
    ids = [r.id for r in order_rows]
    line_rows = (
        await conn.execute(
            select(order_lines)
            .where(order_lines.c.order_id.in_(ids))
            .order_by(order_lines.c.order_id, order_lines.c.position)
        )
    ).all()
    by_order: dict[UUID, list[OrderLineView]] = {oid: [] for oid in ids}
    for line in line_rows:
        by_order[line.order_id].append(
            OrderLineView(
                item_id=line.item_id,
                position=line.position,
                name_en=line.name_en,
                name_hi=line.name_hi,
                qty=line.qty,
                unit_price_paise=line.unit_price_paise,
                options=tuple(line.options),
                line_total_paise=line.line_total_paise,
            )
        )
    return [
        OrderView(
            id=row.id,
            cart_id=row.cart_id,
            number=row.number,
            status=row.status,
            payment_status=row.payment_status,
            channel=row.channel,
            table_number=row.table_number,
            note=row.note,
            lines=tuple(by_order[row.id]),
            totals=Totals(
                subtotal_paise=row.subtotal_paise,
                packaging_paise=row.packaging_paise,
                tax_paise=row.tax_paise,
                total_paise=row.total_paise,
                tax_rate_bps=row.tax_rate_bps,
            ),
            version=row.version,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in order_rows
    ]


@dataclass(frozen=True, slots=True)
class TodayOrdersSummary:
    business_date: date
    orders_today: int
    by_status: dict[str, int]
    paid_orders_today: int
    test_revenue_paise_today: int
    gross_orders_paise_today: int


async def summarize_today(
    conn: AsyncConnection, restaurant_id: UUID, restaurant_tz: str
) -> TodayOrdersSummary:
    """Aggregate today's order counts and test-mode revenue in integer paise (I2, I6)."""
    business_date: date = (
        await conn.execute(select(cast(func.timezone(restaurant_tz, func.now()), Date)))
    ).scalar_one()
    rows = (
        await conn.execute(
            select(
                orders.c.status,
                orders.c.payment_status,
                orders.c.total_paise,
            ).where(
                orders.c.restaurant_id == restaurant_id,
                orders.c.business_date == business_date,
            )
        )
    ).all()
    by_status: dict[str, int] = {}
    paid_orders = 0
    test_revenue = 0
    gross_orders = 0
    for r in rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
        if r.status != "cancelled":
            gross_orders += int(r.total_paise)
        if r.payment_status == "paid":
            paid_orders += 1
            test_revenue += int(r.total_paise)
    return TodayOrdersSummary(
        business_date=business_date,
        orders_today=len(rows),
        by_status=by_status,
        paid_orders_today=paid_orders,
        test_revenue_paise_today=test_revenue,
        gross_orders_paise_today=gross_orders,
    )


async def _order_by_key(conn: AsyncConnection, key: str) -> Row[Any, Any] | None:
    result = await conn.execute(
        select(orders.c.id, orders.c.cart_id).where(orders.c.idempotency_key == key)
    )
    return result.first()


def _check_replay(existing: Row[Any, Any], cart_id: UUID) -> UUID:
    if existing.cart_id != cart_id:
        raise ConflictError(
            "IDEMPOTENCY_KEY_REUSED",
            "this idempotency key was already used for another cart",
            {},
        )
    order_id: UUID = existing.id
    return order_id


async def place_order(
    engine: AsyncEngine,
    signer: ConfirmationSigner,
    *,
    cart_id: UUID,
    cart_version: int,
    confirmation_token: str,
    idempotency_key: str,
) -> tuple[OrderView, bool]:
    """Return ``(order, created)``. Runs its own transaction."""
    try:
        async with engine.begin() as conn:
            return await _place(
                conn, signer, cart_id, cart_version, confirmation_token, idempotency_key
            )
    except IntegrityError as exc:
        if IDEMPOTENCY_CONSTRAINT not in str(exc.orig):
            raise
    # Another transaction committed this key (for another cart) while we worked.
    async with engine.connect() as conn:
        existing = await _order_by_key(conn, idempotency_key)
        if existing is None:  # pragma: no cover - the violation proves the row exists
            raise RuntimeError("idempotency key conflict without a stored order")
        return await get_order(conn, _check_replay(existing, cart_id)), False


async def _place(
    conn: AsyncConnection,
    signer: ConfirmationSigner,
    cart_id: UUID,
    cart_version: int,
    token: str,
    key: str,
) -> tuple[OrderView, bool]:
    existing = await _order_by_key(conn, key)
    if existing is not None:
        return await get_order(conn, _check_replay(existing, cart_id)), False

    cart_row = await lock_cart(conn, cart_id)
    # A parallel request with this key may have committed while we waited for the lock.
    existing = await _order_by_key(conn, key)
    if existing is not None:
        return await get_order(conn, _check_replay(existing, cart_id)), False

    if cart_row.status != "open":
        raise ConflictError(
            "CART_NOT_OPEN", f"cart is {cart_row.status}", {"status": cart_row.status}
        )
    if cart_row.version != cart_version:
        raise ConflictError(
            "VERSION_CONFLICT",
            "the cart changed after the read-back; read it back again",
            {"expected_version": cart_version, "current_version": cart_row.version},
        )
    try:
        claims = signer.verify(token, cart_id=cart_id, cart_version=cart_version)
    except TokenError as exc:
        raise ConflictError(
            "INVALID_TOKEN",
            "the confirmation token is not valid for this cart; read the order back again",
            {"reason": exc.reason},
        ) from exc

    cart = await get_cart(conn, cart_id)
    if not cart.lines:
        raise ConflictError("EMPTY_CART", "the cart has no items", {})
    if cart.unavailable:
        raise ConflictError(
            "ITEM_UNAVAILABLE",
            "some items are no longer available",
            await unavailable_details(conn, cart.unavailable),
        )
    if cart.totals.total_paise != claims.total_paise:
        raise ConflictError(
            "PRICE_CHANGED",
            "the total changed after the read-back; read the order back again",
            {
                "confirmed_total_paise": claims.total_paise,
                "current_total_paise": cart.totals.total_paise,
            },
        )

    restaurant = cart.restaurant
    business_date: date = (
        await conn.execute(select(cast(func.timezone(restaurant.timezone, func.now()), Date)))
    ).scalar_one()
    counter = pg_insert(order_counters).values(
        restaurant_id=restaurant.id, business_date=business_date, last_seq=1
    )
    seq: int = (
        await conn.execute(
            counter.on_conflict_do_update(
                index_elements=["restaurant_id", "business_date"],
                set_={"last_seq": order_counters.c.last_seq + 1},
            ).returning(order_counters.c.last_seq)
        )
    ).scalar_one()

    order_id = uuid.uuid4()
    number = order_number(restaurant.order_prefix, business_date, seq)
    totals = cart.totals
    await conn.execute(
        insert(orders).values(
            id=order_id,
            restaurant_id=restaurant.id,
            cart_id=cart_id,
            number=number,
            business_date=business_date,
            daily_seq=seq,
            channel=cart.channel,
            table_id=cart_row.table_id,
            phone_hash=cart_row.phone_hash,
            subtotal_paise=totals.subtotal_paise,
            tax_paise=totals.tax_paise,
            packaging_paise=totals.packaging_paise,
            total_paise=totals.total_paise,
            tax_rate_bps=totals.tax_rate_bps,
            note=cart.note,
            idempotency_key=key,
        )
    )
    await conn.execute(
        insert(order_lines),
        [
            {
                "id": uuid.uuid4(),
                "order_id": order_id,
                "item_id": line.item.id,
                "position": pos,
                "name_en": line.item.name_en,
                "name_hi": line.item.name_hi,
                "qty": line.qty,
                "unit_price_paise": line.unit_price_paise,
                "options": [
                    {
                        "option_id": str(o.id),
                        "group_key": o.group_key,
                        "slug": o.slug,
                        "name_en": o.name_en,
                        "name_hi": o.name_hi,
                        "price_delta_paise": o.price_delta_paise,
                    }
                    for o in line.options
                ],
                "line_total_paise": line.line_total_paise,
            }
            for pos, line in enumerate(cart.lines, start=1)
        ],
    )
    await conn.execute(
        update(carts)
        .where(carts.c.id == cart_id)
        .values(status="ordered", version=carts.c.version + 1, updated_at=func.now())
    )
    await emit(
        conn,
        aggregate_type="order",
        aggregate_id=order_id,
        event_type="order.placed",
        payload={
            "order_id": order_id,
            "number": number,
            "cart_id": cart_id,
            "channel": cart.channel,
            "table_number": cart.table_number,
            "total_paise": totals.total_paise,
            "has_contact": cart_row.phone_hash is not None,
            "version": 1,
        },
    )
    return await get_order(conn, order_id), True


async def transition(
    conn: AsyncConnection, order_id: UUID, *, to: str, expected_version: int
) -> OrderView:
    row = (
        await conn.execute(
            select(orders.c.status, orders.c.version, orders.c.number)
            .where(orders.c.id == order_id)
            .with_for_update()
        )
    ).first()
    if row is None:
        raise NotFoundError("ORDER_NOT_FOUND", "no such order", {"order_id": str(order_id)})
    if row.version != expected_version:
        raise ConflictError(
            "VERSION_CONFLICT",
            "the order changed since it was last read",
            {
                "expected_version": expected_version,
                "current_version": row.version,
                "current_status": row.status,
            },
        )
    if not can_transition(row.status, to):
        raise ConflictError(
            "INVALID_TRANSITION",
            f"an order that is {row.status} cannot become {to}",
            {"from": row.status, "to": to, "allowed": sorted(TRANSITIONS.get(row.status, ()))},
        )
    version: int = (
        await conn.execute(
            update(orders)
            .where(orders.c.id == order_id)
            .values(status=to, version=orders.c.version + 1, updated_at=func.now())
            .returning(orders.c.version)
        )
    ).scalar_one()
    await emit(
        conn,
        aggregate_type="order",
        aggregate_id=order_id,
        event_type="order.status_changed",
        payload={
            "order_id": order_id,
            "number": row.number,
            "from": row.status,
            "to": to,
            "version": version,
        },
    )
    return await get_order(conn, order_id)


@dataclass(frozen=True, slots=True)
class WhatsappTargetView:
    order: OrderView
    consented: bool
    phone: str | None
    last_inbound_at: datetime | None
    payment_link_id: str | None
    payment_link_url: str | None
    payment_link_expires_at: datetime | None
    placed_notified_at: datetime | None
    paid_notified_at: datetime | None


@dataclass(frozen=True, slots=True)
class PaymentLinkView:
    order_id: UUID
    payment_link_id: str
    payment_link_url: str
    expires_at: datetime | None
    created: bool


@dataclass(frozen=True, slots=True)
class PaymentWebhookResult:
    duplicate: bool
    changed: bool
    order: OrderView | None


async def get_latest_order_for_phone(conn: AsyncConnection, phone_hash: str) -> OrderView | None:
    order_id = (
        await conn.execute(
            select(orders.c.id)
            .where(orders.c.phone_hash == phone_hash)
            .order_by(orders.c.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if order_id is None:
        return None
    return await get_order(conn, order_id)


async def get_whatsapp_target(
    conn: AsyncConnection, cipher: PhoneCipher, order_id: UUID
) -> WhatsappTargetView:
    """Return an order's decrypted WhatsApp destination only when consent was recorded."""
    row = (
        await conn.execute(
            select(
                orders.c.id,
                orders.c.phone_hash,
                orders.c.payment_link_id,
                orders.c.payment_link_url,
                orders.c.payment_link_expires_at,
                orders.c.placed_notified_at,
                orders.c.paid_notified_at,
                guest_contacts.c.phone_encrypted,
                guest_contacts.c.whatsapp_consent,
                guest_contacts.c.last_inbound_at,
            )
            .outerjoin(guest_contacts, guest_contacts.c.phone_hash == orders.c.phone_hash)
            .where(orders.c.id == order_id)
        )
    ).first()
    if row is None:
        raise NotFoundError("ORDER_NOT_FOUND", "no such order", {"order_id": str(order_id)})
    order = await get_order(conn, order_id)
    consented = bool(row.whatsapp_consent and row.phone_encrypted)
    phone = cipher.decrypt(row.phone_encrypted) if consented else None
    return WhatsappTargetView(
        order=order,
        consented=consented,
        phone=phone,
        last_inbound_at=row.last_inbound_at,
        payment_link_id=row.payment_link_id,
        payment_link_url=row.payment_link_url,
        payment_link_expires_at=row.payment_link_expires_at,
        placed_notified_at=row.placed_notified_at,
        paid_notified_at=row.paid_notified_at,
    )


async def save_payment_link(
    conn: AsyncConnection,
    order_id: UUID,
    *,
    payment_link_id: str,
    payment_link_url: str,
    expires_at: datetime | None,
) -> PaymentLinkView:
    """Persist a Razorpay test-mode payment link idempotently (keeps the first link)."""
    row = (
        await conn.execute(
            select(
                orders.c.id,
                orders.c.payment_link_id,
                orders.c.payment_link_url,
                orders.c.payment_link_expires_at,
            )
            .where(orders.c.id == order_id)
            .with_for_update()
        )
    ).first()
    if row is None:
        raise NotFoundError("ORDER_NOT_FOUND", "no such order", {"order_id": str(order_id)})
    if row.payment_link_id is not None and row.payment_link_url is not None:
        return PaymentLinkView(
            order_id=order_id,
            payment_link_id=row.payment_link_id,
            payment_link_url=row.payment_link_url,
            expires_at=row.payment_link_expires_at,
            created=False,
        )
    await conn.execute(
        update(orders)
        .where(orders.c.id == order_id)
        .values(
            payment_link_id=payment_link_id,
            payment_link_url=payment_link_url,
            payment_link_expires_at=expires_at,
            updated_at=func.now(),
        )
    )
    return PaymentLinkView(
        order_id=order_id,
        payment_link_id=payment_link_id,
        payment_link_url=payment_link_url,
        expires_at=expires_at,
        created=True,
    )


async def mark_notified(conn: AsyncConnection, order_id: UUID, *, kind: str) -> bool:
    """Record that a WhatsApp notification was sent; returns True if newly marked."""
    column = orders.c.placed_notified_at if kind == "placed" else orders.c.paid_notified_at
    row = (
        await conn.execute(
            select(orders.c.id, column).where(orders.c.id == order_id).with_for_update()
        )
    ).first()
    if row is None:
        raise NotFoundError("ORDER_NOT_FOUND", "no such order", {"order_id": str(order_id)})
    if row[1] is not None:
        return False
    values = {"updated_at": func.now(), column.name: func.now()}
    await conn.execute(update(orders).where(orders.c.id == order_id).values(**values))
    return True


async def record_payment_webhook(
    conn: AsyncConnection,
    *,
    source: str,
    event_id: str,
    order_number: str,
    payment_link_id: str | None,
    payment_id: str | None,
    amount_paise: int | None,
    payment_status: str,
) -> PaymentWebhookResult:
    """Dedupe a Razorpay webhook event and apply payment state transition idempotently (I2, I8)."""
    inserted = (
        await conn.execute(
            pg_insert(processed_webhooks)
            .values(source=source, event_id=event_id)
            .on_conflict_do_nothing(index_elements=["source", "event_id"])
            .returning(processed_webhooks.c.id)
        )
    ).first()
    if inserted is None:
        existing_id = (
            await conn.execute(select(orders.c.id).where(orders.c.number == order_number))
        ).scalar_one_or_none()
        return PaymentWebhookResult(
            duplicate=True,
            changed=False,
            order=await get_order(conn, existing_id) if existing_id is not None else None,
        )

    row = (
        await conn.execute(
            select(
                orders.c.id,
                orders.c.number,
                orders.c.payment_status,
                orders.c.total_paise,
                orders.c.payment_link_id,
                orders.c.version,
            )
            .where(orders.c.number == order_number)
            .with_for_update()
        )
    ).first()
    if row is None:
        raise NotFoundError("ORDER_NOT_FOUND", "no such order", {"order_number": order_number})

    if payment_status == "paid":
        if amount_paise is not None and amount_paise != row.total_paise:
            raise ConflictError(
                "AMOUNT_MISMATCH",
                "paid amount does not match the order total",
                {"expected_paise": row.total_paise, "received_paise": amount_paise},
            )
        if row.payment_status == "paid":
            return PaymentWebhookResult(
                duplicate=False, changed=False, order=await get_order(conn, row.id)
            )
        new_version: int = (
            await conn.execute(
                update(orders)
                .where(orders.c.id == row.id)
                .values(
                    payment_status="paid",
                    payment_id=payment_id,
                    payment_link_id=row.payment_link_id or payment_link_id,
                    paid_at=func.now(),
                    version=orders.c.version + 1,
                    updated_at=func.now(),
                )
                .returning(orders.c.version)
            )
        ).scalar_one()
        await emit(
            conn,
            aggregate_type="order",
            aggregate_id=row.id,
            event_type="order.paid",
            payload={
                "order_id": row.id,
                "number": row.number,
                "total_paise": row.total_paise,
                "payment_id": payment_id,
                "version": new_version,
            },
        )
        return PaymentWebhookResult(
            duplicate=False, changed=True, order=await get_order(conn, row.id)
        )

    if payment_status == "failed" and row.payment_status == "pending":
        new_version = (
            await conn.execute(
                update(orders)
                .where(orders.c.id == row.id)
                .values(
                    payment_status="failed",
                    version=orders.c.version + 1,
                    updated_at=func.now(),
                )
                .returning(orders.c.version)
            )
        ).scalar_one()
        await emit(
            conn,
            aggregate_type="order",
            aggregate_id=row.id,
            event_type="order.payment_failed",
            payload={
                "order_id": row.id,
                "number": row.number,
                "version": new_version,
            },
        )
        return PaymentWebhookResult(
            duplicate=False, changed=True, order=await get_order(conn, row.id)
        )

    return PaymentWebhookResult(duplicate=False, changed=False, order=await get_order(conn, row.id))
