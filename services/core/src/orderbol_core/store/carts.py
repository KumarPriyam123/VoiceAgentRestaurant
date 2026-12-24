"""Cart engine over Postgres.

Every mutation locks the cart row (``SELECT ... FOR UPDATE``), checks that the
cart is open and, if the caller sent one, that ``expected_version`` matches;
then it changes lines, increments ``carts.version`` and writes an outbox event,
all in the caller's transaction.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Row, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.domain import readback
from orderbol_core.domain.confirmation import ConfirmationSigner
from orderbol_core.domain.pricing import (
    ItemSpec,
    OptionError,
    PricedLine,
    Totals,
    compute_totals,
    price_line,
    resolve_options,
)
from orderbol_core.errors import ConflictError, InvalidError, NotFoundError
from orderbol_core.schema import LINE_QTY_MAX, cart_lines, carts, tables
from orderbol_core.store.menu import Restaurant, alternatives, get_restaurant, load_item_specs
from orderbol_core.store.outbox import emit

MAX_LINES = 25


@dataclass(frozen=True, slots=True)
class CartView:
    id: UUID
    restaurant: Restaurant
    channel: str
    table_number: int | None
    status: str
    version: int
    note: str | None
    lines: tuple[PricedLine, ...]
    unavailable: tuple[ItemSpec, ...]
    totals: Totals


@dataclass(frozen=True, slots=True)
class Readback:
    cart: CartView
    text_en: str
    text_hi: str
    text_hinglish: str
    confirmation_token: str
    expires_at: int


async def unavailable_details(conn: AsyncConnection, items: tuple[ItemSpec, ...]) -> dict[str, Any]:
    """Which items are sold out, each with menu-data alternatives to offer instead."""
    alts = await alternatives(conn, (i.id for i in items))
    return {
        "items": [
            {
                "item_id": str(i.id),
                "name_en": i.name_en,
                "name_hi": i.name_hi,
                "alternatives": alts.get(i.id, []),
            }
            for i in items
        ]
    }


async def lock_cart(conn: AsyncConnection, cart_id: UUID) -> Row[Any]:
    row = (await conn.execute(select(carts).where(carts.c.id == cart_id).with_for_update())).first()
    if row is None:
        raise NotFoundError("CART_NOT_FOUND", "no such cart", {"cart_id": str(cart_id)})
    return row


def require_open(row: Row[Any], expected_version: int | None) -> None:
    if row.status != "open":
        raise ConflictError("CART_NOT_OPEN", f"cart is {row.status}", {"status": row.status})
    if expected_version is not None and expected_version != row.version:
        raise ConflictError(
            "VERSION_CONFLICT",
            "the cart changed since it was last read",
            {"expected_version": expected_version, "current_version": row.version},
        )


async def _bump(conn: AsyncConnection, cart_id: UUID) -> int:
    result = await conn.execute(
        update(carts)
        .where(carts.c.id == cart_id)
        .values(version=carts.c.version + 1, updated_at=func.now())
        .returning(carts.c.version)
    )
    version: int = result.scalar_one()
    return version


async def _event(
    conn: AsyncConnection, cart_id: UUID, event_type: str, payload: dict[str, Any]
) -> None:
    await emit(
        conn,
        aggregate_type="cart",
        aggregate_id=cart_id,
        event_type=event_type,
        payload={"cart_id": cart_id, **payload},
    )


async def create_cart(
    conn: AsyncConnection,
    restaurant: Restaurant,
    *,
    channel: str,
    table_number: int | None,
    phone_hash: str | None,
) -> CartView:
    table_id = None
    if channel == "dine_in":
        table_id = (
            await conn.execute(
                select(tables.c.id).where(
                    tables.c.restaurant_id == restaurant.id, tables.c.number == table_number
                )
            )
        ).scalar_one_or_none()
        if table_id is None:
            raise InvalidError("UNKNOWN_TABLE", "no such table", {"table_number": table_number})
    cart_id = uuid.uuid4()
    await conn.execute(
        insert(carts).values(
            id=cart_id,
            restaurant_id=restaurant.id,
            channel=channel,
            table_id=table_id,
            phone_hash=phone_hash,
        )
    )
    await _event(conn, cart_id, "cart.created", {"channel": channel, "table_number": table_number})
    return await get_cart(conn, cart_id)


async def get_cart(conn: AsyncConnection, cart_id: UUID) -> CartView:
    row = (
        await conn.execute(
            select(carts, tables.c.number.label("table_number"))
            .outerjoin(tables, tables.c.id == carts.c.table_id)
            .where(carts.c.id == cart_id)
        )
    ).first()
    if row is None:
        raise NotFoundError("CART_NOT_FOUND", "no such cart", {"cart_id": str(cart_id)})
    restaurant = await get_restaurant(conn, id=row.restaurant_id)
    line_rows = (
        await conn.execute(
            select(cart_lines)
            .where(cart_lines.c.cart_id == cart_id)
            .order_by(cart_lines.c.position)
        )
    ).all()
    specs = await load_item_specs(conn, restaurant.id, (r.item_id for r in line_rows))
    priced: list[PricedLine] = []
    for r in line_rows:
        try:
            priced.append(price_line(r.id, specs[r.item_id], r.qty, r.option_ids))
        except OptionError as exc:
            # Only possible if the menu's options changed after the line was added.
            raise ConflictError(
                "OPTIONS_CHANGED",
                "an item's options changed on the menu; remove the line and add it again",
                {"line_id": str(r.id), **exc.details},
            ) from exc
    unavailable = tuple(
        spec
        for spec in (specs[i] for i in dict.fromkeys(r.item_id for r in line_rows))
        if not spec.available
    )
    totals = compute_totals(
        [p.line_total_paise for p in priced],
        channel=row.channel,
        tax_rate_bps=restaurant.tax_rate_bps,
        packaging_fee_paise=restaurant.packaging_fee_paise,
    )
    return CartView(
        id=row.id,
        restaurant=restaurant,
        channel=row.channel,
        table_number=row.table_number,
        status=row.status,
        version=row.version,
        note=row.note,
        lines=tuple(priced),
        unavailable=unavailable,
        totals=totals,
    )


async def add_line(
    conn: AsyncConnection,
    cart_id: UUID,
    *,
    item_id: UUID,
    qty: int,
    option_ids: list[UUID],
    expected_version: int | None,
) -> CartView:
    cart = await lock_cart(conn, cart_id)
    require_open(cart, expected_version)
    spec = (await load_item_specs(conn, cart.restaurant_id, [item_id])).get(item_id)
    if spec is None:
        raise NotFoundError("ITEM_NOT_FOUND", "no such menu item", {"item_id": str(item_id)})
    if not spec.available:
        raise ConflictError(
            "ITEM_UNAVAILABLE", "item is not available", await unavailable_details(conn, (spec,))
        )
    try:
        options = resolve_options(spec, option_ids)
    except OptionError as exc:
        raise InvalidError("INVALID_OPTIONS", str(exc), exc.details) from exc
    resolved = [o.id for o in options]

    same = (
        await conn.execute(
            select(cart_lines.c.id, cart_lines.c.qty).where(
                cart_lines.c.cart_id == cart_id,
                cart_lines.c.item_id == item_id,
                cart_lines.c.option_ids == resolved,
            )
        )
    ).first()
    if same is not None:
        new_qty = same.qty + qty
        if new_qty > LINE_QTY_MAX:
            raise InvalidError(
                "QTY_LIMIT",
                f"at most {LINE_QTY_MAX} of one item per line",
                {"max": LINE_QTY_MAX, "current": same.qty},
            )
        line_id = same.id
        await conn.execute(update(cart_lines).where(cart_lines.c.id == line_id).values(qty=new_qty))
    else:
        stats = (
            await conn.execute(
                select(func.count(), func.coalesce(func.max(cart_lines.c.position), 0)).where(
                    cart_lines.c.cart_id == cart_id
                )
            )
        ).one()
        if stats[0] >= MAX_LINES:
            raise InvalidError(
                "LINE_LIMIT", f"a cart holds at most {MAX_LINES} lines", {"max": MAX_LINES}
            )
        line_id = uuid.uuid4()
        new_qty = qty
        await conn.execute(
            insert(cart_lines).values(
                id=line_id,
                cart_id=cart_id,
                item_id=item_id,
                qty=qty,
                option_ids=resolved,
                position=stats[1] + 1,
            )
        )
    version = await _bump(conn, cart_id)
    await _event(
        conn,
        cart_id,
        "cart.line_added",
        {
            "line_id": line_id,
            "item_id": item_id,
            "option_ids": resolved,
            "qty_added": qty,
            "qty": new_qty,
            "merged": same is not None,
            "version": version,
        },
    )
    return await get_cart(conn, cart_id)


async def update_line(
    conn: AsyncConnection, cart_id: UUID, line_id: UUID, *, qty: int, expected_version: int | None
) -> CartView:
    cart = await lock_cart(conn, cart_id)
    require_open(cart, expected_version)
    changed = await conn.execute(
        update(cart_lines)
        .where(cart_lines.c.id == line_id, cart_lines.c.cart_id == cart_id)
        .values(qty=qty)
        .returning(cart_lines.c.id)
    )
    if changed.first() is None:
        raise NotFoundError(
            "LINE_NOT_FOUND", "no such line in this cart", {"line_id": str(line_id)}
        )
    version = await _bump(conn, cart_id)
    await _event(
        conn, cart_id, "cart.line_updated", {"line_id": line_id, "qty": qty, "version": version}
    )
    return await get_cart(conn, cart_id)


async def remove_line(
    conn: AsyncConnection, cart_id: UUID, line_id: UUID, *, expected_version: int | None
) -> CartView:
    cart = await lock_cart(conn, cart_id)
    require_open(cart, expected_version)
    removed = await conn.execute(
        delete(cart_lines)
        .where(cart_lines.c.id == line_id, cart_lines.c.cart_id == cart_id)
        .returning(cart_lines.c.id)
    )
    if removed.first() is None:
        raise NotFoundError(
            "LINE_NOT_FOUND", "no such line in this cart", {"line_id": str(line_id)}
        )
    version = await _bump(conn, cart_id)
    await _event(conn, cart_id, "cart.line_removed", {"line_id": line_id, "version": version})
    return await get_cart(conn, cart_id)


async def set_note(
    conn: AsyncConnection, cart_id: UUID, *, note: str | None, expected_version: int | None
) -> CartView:
    """Store the guest's note exactly as given (I9: it is data for the kitchen).

    An empty note clears it. The note never changes prices, options or rules.
    """
    cart = await lock_cart(conn, cart_id)
    require_open(cart, expected_version)
    value = note or None
    await conn.execute(update(carts).where(carts.c.id == cart_id).values(note=value))
    version = await _bump(conn, cart_id)
    # The note text stays out of the event: events are fanned out to other systems.
    await _event(
        conn, cart_id, "cart.note_set", {"has_note": value is not None, "version": version}
    )
    return await get_cart(conn, cart_id)


async def request_confirmation(
    conn: AsyncConnection,
    signer: ConfirmationSigner,
    cart_id: UUID,
    *,
    expected_version: int | None,
) -> Readback:
    """Price the cart, render the read-back and sign a token bound to this version and total."""
    cart_row = await lock_cart(conn, cart_id)
    require_open(cart_row, expected_version)
    cart = await get_cart(conn, cart_id)
    if not cart.lines:
        raise ConflictError("EMPTY_CART", "the cart has no items", {})
    if cart.unavailable:
        raise ConflictError(
            "ITEM_UNAVAILABLE",
            "some items are no longer available",
            await unavailable_details(conn, cart.unavailable),
        )
    token, expires_at = signer.issue(cart.id, cart.version, cart.totals.total_paise)
    await _event(
        conn,
        cart_id,
        "cart.readback_issued",
        {
            "version": cart.version,
            "total_paise": cart.totals.total_paise,
            "expires_at": expires_at,
        },
    )
    return Readback(
        cart=cart,
        text_en=readback.text_en(cart.lines, cart.totals, cart.note),
        text_hi=readback.text_hi(cart.lines, cart.totals, cart.note),
        text_hinglish=readback.text_hinglish(cart.lines, cart.totals, cart.note),
        confirmation_token=token,
        expires_at=expires_at,
    )
