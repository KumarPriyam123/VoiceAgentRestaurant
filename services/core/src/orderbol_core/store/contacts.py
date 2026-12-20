"""Guest WhatsApp contacts, consent storage, and inbound webhook dedupe (I7, I8)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.domain.phone import PhoneCipher, PhoneError, mask_phone, normalize_phone
from orderbol_core.errors import InvalidError, NotFoundError
from orderbol_core.schema import carts, guest_contacts, orders, processed_webhooks
from orderbol_core.store.carts import CartView, get_cart, lock_cart, require_open
from orderbol_core.store.orders import OrderView, get_latest_order_for_phone, get_order
from orderbol_core.store.outbox import emit


@dataclass(frozen=True, slots=True)
class ContactView:
    phone_hash: str
    masked_phone: str
    whatsapp_consent: bool


@dataclass(frozen=True, slots=True)
class InboundWhatsappResult:
    duplicate: bool
    phone_hash: str | None
    masked_phone: str | None
    last_inbound_at: datetime | None
    latest_order: OrderView | None


def _normalize_or_raise(phone: str) -> str:
    try:
        return normalize_phone(phone)
    except PhoneError as exc:
        raise InvalidError("INVALID_PHONE", str(exc), {}) from exc


async def upsert_contact(
    conn: AsyncConnection,
    cipher: PhoneCipher,
    *,
    phone: str,
    whatsapp_consent: bool,
) -> ContactView:
    """Validate, hash and encrypt a guest's consented WhatsApp number."""
    if not whatsapp_consent:
        raise InvalidError("CONSENT_REQUIRED", "explicit WhatsApp consent is required", {})
    digits = _normalize_or_raise(phone)
    phone_hash = cipher.hash(digits)
    encrypted = cipher.encrypt(digits)
    now = func.now()
    stmt = pg_insert(guest_contacts).values(
        phone_hash=phone_hash,
        phone_encrypted=encrypted,
        whatsapp_consent=True,
        whatsapp_consented_at=now,
    )
    await conn.execute(
        stmt.on_conflict_do_update(
            index_elements=["phone_hash"],
            set_={
                "phone_encrypted": encrypted,
                "whatsapp_consent": True,
                "whatsapp_consented_at": func.coalesce(guest_contacts.c.whatsapp_consented_at, now),
                "updated_at": now,
            },
        )
    )
    return ContactView(
        phone_hash=phone_hash,
        masked_phone=mask_phone(digits),
        whatsapp_consent=True,
    )


async def attach_cart_contact(
    conn: AsyncConnection,
    cipher: PhoneCipher,
    cart_id: UUID,
    *,
    phone: str,
    whatsapp_consent: bool,
) -> tuple[CartView, ContactView]:
    """Attach a consented WhatsApp contact to an open cart without changing its items."""
    contact = await upsert_contact(conn, cipher, phone=phone, whatsapp_consent=whatsapp_consent)
    cart_row = await lock_cart(conn, cart_id)
    require_open(cart_row, None)
    await conn.execute(
        update(carts)
        .where(carts.c.id == cart_id)
        .values(phone_hash=contact.phone_hash, updated_at=func.now())
    )
    return await get_cart(conn, cart_id), contact


async def attach_order_contact(
    conn: AsyncConnection,
    cipher: PhoneCipher,
    order_id: UUID,
    *,
    phone: str,
    whatsapp_consent: bool,
) -> tuple[OrderView, ContactView]:
    """Attach a consented WhatsApp contact to a placed order and emit an outbox event."""
    contact = await upsert_contact(conn, cipher, phone=phone, whatsapp_consent=whatsapp_consent)
    row = (
        await conn.execute(
            select(orders.c.id, orders.c.number, orders.c.total_paise)
            .where(orders.c.id == order_id)
            .with_for_update()
        )
    ).first()
    if row is None:
        raise NotFoundError("ORDER_NOT_FOUND", "no such order", {"order_id": str(order_id)})
    await conn.execute(
        update(orders)
        .where(orders.c.id == order_id)
        .values(phone_hash=contact.phone_hash, updated_at=func.now())
    )
    await emit(
        conn,
        aggregate_type="order",
        aggregate_id=order_id,
        event_type="order.contact_attached",
        payload={
            "order_id": order_id,
            "number": row.number,
            "total_paise": row.total_paise,
            "has_contact": True,
        },
    )
    return await get_order(conn, order_id), contact


async def record_inbound_whatsapp(
    conn: AsyncConnection,
    cipher: PhoneCipher,
    *,
    event_id: str,
    phone: str,
    received_at: datetime,
) -> InboundWhatsappResult:
    """Dedupe an inbound WhatsApp message, refresh its 24-hour window, and load latest order."""
    inserted = (
        await conn.execute(
            pg_insert(processed_webhooks)
            .values(source="whatsapp", event_id=event_id)
            .on_conflict_do_nothing(index_elements=["source", "event_id"])
            .returning(processed_webhooks.c.id)
        )
    ).first()
    if inserted is None:
        return InboundWhatsappResult(
            duplicate=True,
            phone_hash=None,
            masked_phone=None,
            last_inbound_at=None,
            latest_order=None,
        )

    digits = _normalize_or_raise(phone)
    phone_hash = cipher.hash(digits)
    encrypted = cipher.encrypt(digits)
    now = func.now()
    stmt = pg_insert(guest_contacts).values(
        phone_hash=phone_hash,
        phone_encrypted=encrypted,
        whatsapp_consent=False,
        last_inbound_at=received_at,
    )
    last_inbound: datetime = (
        await conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["phone_hash"],
                set_={
                    "phone_encrypted": func.coalesce(guest_contacts.c.phone_encrypted, encrypted),
                    "last_inbound_at": func.greatest(
                        func.coalesce(guest_contacts.c.last_inbound_at, received_at), received_at
                    ),
                    "updated_at": now,
                },
            ).returning(guest_contacts.c.last_inbound_at)
        )
    ).scalar_one()

    latest = await get_latest_order_for_phone(conn, phone_hash)
    return InboundWhatsappResult(
        duplicate=False,
        phone_hash=phone_hash,
        masked_phone=mask_phone(digits),
        last_inbound_at=last_inbound,
        latest_order=latest,
    )
