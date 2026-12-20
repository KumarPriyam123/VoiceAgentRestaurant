"""Phone normalization, keyed hashing, AES-256-GCM encryption, consent and inbound dedupe."""

from __future__ import annotations

import datetime as dt
import io
import json
import logging
import secrets

import pytest
from core_testkit import Api, fetch_all, fetch_outbox
from sqlalchemy import select

from orderbol_core.domain.phone import PhoneCipher, PhoneError, mask_phone, normalize_phone
from orderbol_core.schema import carts, guest_contacts, orders
from pycommon.log import JsonFormatter


def test_phone_normalization_and_masking() -> None:
    assert normalize_phone("9876543210") == "919876543210"
    assert normalize_phone("09876543210") == "919876543210"
    assert normalize_phone("+91 98765-43210") == "919876543210"
    assert normalize_phone("919876543210") == "919876543210"
    assert normalize_phone("+1 555 123 4567") == "15551234567"
    assert mask_phone("919876543210") == "**********10"

    for bad in ("", "12345", "5555555555", "abc9876543210"):
        with pytest.raises(PhoneError):
            normalize_phone(bad)


def test_phone_cipher_hashes_deterministically_and_encrypts_with_random_nonce() -> None:
    cipher = PhoneCipher(
        hash_secret=secrets.token_hex(24),
        encryption_key=secrets.token_hex(24),
    )
    other = PhoneCipher(
        hash_secret=secrets.token_hex(24),
        encryption_key=secrets.token_hex(24),
    )
    digits = "919876543210"
    h1 = cipher.hash(digits)
    h2 = cipher.hash(digits)
    assert h1 == h2
    assert len(h1) == 64
    assert h1 != other.hash(digits)

    c1 = cipher.encrypt(digits)
    c2 = cipher.encrypt(digits)
    assert c1 != c2  # fresh 96-bit nonce every time
    assert digits not in c1
    assert "9876543210" not in c1
    assert cipher.decrypt(c1) == digits
    assert cipher.decrypt(c2) == digits

    with pytest.raises(PhoneError):
        other.decrypt(c1)
    with pytest.raises(PhoneError):
        cipher.decrypt(c1[:-2] + "AA")


@pytest.mark.pg
async def test_contact_requires_consent_and_never_stores_plaintext_in_db_or_outbox(
    api: Api, db: str
) -> None:
    raw_phone = "+91 98765 43210"

    denied = await api.post(
        "/contacts", {"phone": raw_phone, "whatsapp_consent": False}, caller="voice"
    )
    assert denied.status_code == 422
    assert denied.json()["error"]["code"] == "CONSENT_REQUIRED"

    cart = await api.new_cart(channel="dine_in", table=3)
    attached = await api.put(
        f"/carts/{cart['id']}/contact",
        {"phone": raw_phone, "whatsapp_consent": True},
        caller="voice",
    )
    assert attached.status_code == 200
    contact = attached.json()["contact"]
    assert contact["masked_phone"] == "**********10"
    assert len(contact["phone_hash"]) == 64

    await api.add(cart["id"], "butter-naan", qty=2)
    rb = (await api.confirm(cart["id"])).json()
    placed = await api.place(cart["id"], rb["cart"]["version"], rb["confirmation_token"])
    assert placed.status_code == 201
    order = placed.json()

    # Plaintext number must never appear in guest_contacts, carts, orders or outbox.
    contact_rows = await fetch_all(db, select(guest_contacts))
    cart_rows = await fetch_all(db, select(carts))
    order_rows = await fetch_all(db, select(orders))
    outbox_rows = await fetch_outbox(db)
    serialized = json.dumps(
        {
            "contacts": [dict(r._mapping) for r in contact_rows],
            "carts": [dict(r._mapping) for r in cart_rows],
            "orders": [dict(r._mapping) for r in order_rows],
            "outbox": outbox_rows,
        },
        default=str,
    )
    assert "9876543210" not in serialized
    assert "98765 43210" not in serialized
    # Outbox payload carries neither raw phone nor phone_hash (DECISIONS).
    placed_event = [e for e in outbox_rows if e["event_type"] == "order.placed"][-1]
    assert placed_event["payload"]["has_contact"] is True
    assert contact["phone_hash"] not in json.dumps(placed_event["payload"])

    # Only gateway may read the decrypted WhatsApp target.
    forbidden = await api.get(f"/orders/{order['id']}/whatsapp-target", caller="voice")
    assert forbidden.status_code == 403
    target_resp = await api.get(f"/orders/{order['id']}/whatsapp-target", caller="gateway")
    assert target_resp.status_code == 200
    target = target_resp.json()
    assert target["consented"] is True
    assert target["phone"] == "919876543210"
    assert target["order"]["number"] == order["number"]


@pytest.mark.pg
async def test_attach_contact_to_placed_order_emits_outbox_event(api: Api, db: str) -> None:
    cart = await api.new_cart()
    await api.add(cart["id"], "kheer")
    rb = (await api.confirm(cart["id"])).json()
    order = (await api.place(cart["id"], rb["cart"]["version"], rb["confirmation_token"])).json()

    before = await api.get(f"/orders/{order['id']}/whatsapp-target", caller="gateway")
    assert before.json()["consented"] is False
    assert before.json()["phone"] is None

    attached = await api.put(
        f"/orders/{order['id']}/contact",
        {"phone": "9811122233", "whatsapp_consent": True},
        caller="mcp",
    )
    assert attached.status_code == 200
    after = await api.get(f"/orders/{order['id']}/whatsapp-target", caller="gateway")
    assert after.json()["consented"] is True
    assert after.json()["phone"] == "919811122233"

    events = [e for e in await fetch_outbox(db) if e["event_type"] == "order.contact_attached"]
    assert len(events) == 1
    assert "9811122233" not in json.dumps(events[0]["payload"])


@pytest.mark.pg
async def test_inbound_whatsapp_dedupes_and_updates_24h_window(api: Api) -> None:
    cart = await api.new_cart()
    await api.put(
        f"/carts/{cart['id']}/contact",
        {"phone": "9876543210", "whatsapp_consent": True},
        caller="voice",
    )
    await api.add(cart["id"], "kheer")
    rb = (await api.confirm(cart["id"])).json()
    order = (await api.place(cart["id"], rb["cart"]["version"], rb["confirmation_token"])).json()

    t1 = dt.datetime(2026, 12, 21, 10, 0, 0, tzinfo=dt.UTC)
    first = await api.post(
        "/webhooks/whatsapp/inbound",
        {"event_id": "wamid.abc123", "phone": "919876543210", "received_at": t1.isoformat()},
        caller="gateway",
    )
    assert first.status_code == 200
    body = first.json()
    assert body["duplicate"] is False
    assert body["masked_phone"] == "**********10"
    assert body["latest_order"]["number"] == order["number"]

    # Replay same message id: duplicate=True, no side effects.
    replay = await api.post(
        "/webhooks/whatsapp/inbound",
        {"event_id": "wamid.abc123", "phone": "919876543210", "received_at": t1.isoformat()},
        caller="gateway",
    )
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True

    target = (await api.get(f"/orders/{order['id']}/whatsapp-target", caller="gateway")).json()
    assert target["last_inbound_at"] is not None


def test_python_json_logger_masks_both_indian_and_international_phone_fields() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter("core"))
    logger = logging.getLogger("orderbol.test.masking")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)

    logger.info(
        "sent message to +91 98765 43210 and 919876543210",
        extra={"phone": "15551234567", "wa_id": "919876543210", "to": "9876543210"},
    )
    line = stream.getvalue()
    for raw in ("9876543210", "98765 43210", "15551234567"):
        assert raw not in line
    parsed = json.loads(line)
    assert parsed["phone"] == "*********67"
    assert parsed["wa_id"] == "**********10"
    assert parsed["to"] == "********10"
