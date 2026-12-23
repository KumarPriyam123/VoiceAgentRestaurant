"""Core P11 automation rules: daily report, abandoned-cart consent & eligibility,
idempotent nudge claims, event deduplication, and HMAC-signed outbox relay to n8n."""

import datetime as dt
import json
import secrets
from typing import Any

import httpx2
from core_testkit import Api
from sqlalchemy import update

from orderbol_core.db import create_engine
from orderbol_core.main import create_app
from orderbol_core.relay import HttpN8nSink, relay_once, sign_webhook_body
from orderbol_core.schema import carts, guest_contacts
from orderbol_core.settings import Settings


async def _make_cart(
    api: Api,
    db: str,
    *,
    age_minutes: int,
    phone: str | None = None,
    consent: bool = False,
    with_item: bool = True,
    place: bool = False,
) -> str:
    cart = await api.new_cart("takeaway")
    cart_id: str = cart["id"]
    if with_item:
        assert (await api.add(cart_id, "butter-chicken", 1)).status_code == 200
    if phone is not None:
        resp = await api.put(
            f"/carts/{cart_id}/contact",
            {"phone": phone, "whatsapp_consent": consent},
        )
        if consent:
            assert resp.status_code == 200, resp.text
        else:
            # Core never stores a number without consent, so the cart keeps no contact.
            assert resp.status_code == 422, resp.text
            assert resp.json()["error"]["code"] == "CONSENT_REQUIRED"
    if place:
        rb = (await api.confirm(cart_id)).json()
        assert (
            await api.place(cart_id, rb["cart"]["version"], rb["confirmation_token"])
        ).status_code == 201
    if age_minutes > 0:
        engine = create_engine(db)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    update(carts)
                    .where(carts.c.id == cart_id)
                    .values(updated_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=age_minutes))
                )
        finally:
            await engine.dispose()
    return cart_id


async def test_abandoned_carts_excludes_unconsented_fresh_empty_and_ordered(
    api: Api, db: str
) -> None:
    # Eligible: open, >= 20 min old, has item, recorded WhatsApp consent, no order.
    eligible = await _make_cart(api, db, age_minutes=30, phone="+919876543210", consent=True)
    # No consent recorded: MUST NOT appear in abandoned list or be claimable (DoD box 3).
    no_consent = await _make_cart(api, db, age_minutes=30, phone="+919876543211", consent=False)
    # No phone at all: excluded.
    await _make_cart(api, db, age_minutes=30, phone=None)
    # Too recent (5 min): excluded.
    await _make_cart(api, db, age_minutes=5, phone="+919876543212", consent=True)
    # Empty cart: excluded.
    await _make_cart(api, db, age_minutes=30, phone="+919876543213", consent=True, with_item=False)
    # Ordered cart: excluded.
    await _make_cart(api, db, age_minutes=30, phone="+919876543214", consent=True, place=True)

    # Guest-facing callers cannot list abandoned carts.
    assert (await api.get("/carts/abandoned", "mcp")).status_code == 403

    listed = (await api.get("/carts/abandoned?min_age_minutes=20", "gateway")).json()["carts"]
    assert [c["cart_id"] for c in listed] == [eligible]
    assert listed[0]["item_count"] == 1
    assert listed[0]["masked_phone"].endswith("10")
    assert "9876543210" not in json.dumps(listed)

    # Even if someone directly claims an unconsented cart, core refuses without leaking any phone.
    denied = await api.post(
        f"/carts/{no_consent}/nudge-claim",
        {"event_id": f"abandoned-cart:{no_consent}"},
        "gateway",
    )
    assert denied.status_code == 200, denied.text
    assert denied.json()["claimed"] is False
    assert denied.json()["reason"] == "no_consent"
    assert denied.json()["phone"] is None

    # Claiming the eligible cart succeeds once; replaying same event_id OR a new event_id refuses.
    first = await api.post(
        f"/carts/{eligible}/nudge-claim",
        {"event_id": f"abandoned-cart:{eligible}"},
        "gateway",
    )
    assert first.status_code == 200, first.text
    assert first.json()["claimed"] is True
    assert first.json()["phone"] == "919876543210"

    replay_same_key = await api.post(
        f"/carts/{eligible}/nudge-claim",
        {"event_id": f"abandoned-cart:{eligible}"},
        "gateway",
    )
    assert replay_same_key.json()["claimed"] is False
    assert replay_same_key.json()["reason"] == "duplicate"

    replay_new_key = await api.post(
        f"/carts/{eligible}/nudge-claim",
        {"event_id": f"abandoned-cart:{eligible}:retry2"},
        "gateway",
    )
    assert replay_new_key.json()["claimed"] is False
    assert replay_new_key.json()["reason"] == "already_nudged"

    # Once nudged, it no longer appears in GET /carts/abandoned.
    after = (await api.get("/carts/abandoned?min_age_minutes=20", "gateway")).json()["carts"]
    assert after == []


async def test_revoked_consent_blocks_nudge_claim(api: Api, db: str) -> None:
    cart_id = await _make_cart(api, db, age_minutes=30, phone="+919876543219", consent=True)
    # Revoke consent directly in guest_contacts before the nudge runs.
    engine = create_engine(db)
    try:
        async with engine.begin() as conn:
            await conn.execute(update(guest_contacts).values(whatsapp_consent=False))
    finally:
        await engine.dispose()

    assert (await api.get("/carts/abandoned", "gateway")).json()["carts"] == []
    claim = await api.post(
        f"/carts/{cart_id}/nudge-claim",
        {"event_id": f"abandoned-cart:{cart_id}"},
        "gateway",
    )
    assert claim.json()["claimed"] is False
    assert claim.json()["reason"] == "no_consent"


async def test_daily_report_and_n8n_caller_scoping(db: str) -> None:
    tokens = {name: secrets.token_hex(24) for name in ("gateway", "mcp", "agent", "voice", "n8n")}
    settings = Settings(
        database_url=db,
        internal_token_gateway=tokens["gateway"],
        internal_token_mcp=tokens["mcp"],
        internal_token_agent=tokens["agent"],
        internal_token_voice=tokens["voice"],
        internal_token_n8n=tokens["n8n"],
        confirm_token_keys=f"k1:{secrets.token_hex(32)}",
        confirm_token_active_kid="k1",
        phone_hash_secret=secrets.token_hex(24),
        phone_encryption_key=secrets.token_hex(24),
        embedding_provider="none",
    )
    app = create_app(settings, embedder=None)
    try:
        async with httpx2.AsyncClient(
            base_url="http://core", transport=httpx2.ASGITransport(app=app)
        ) as client:
            api = Api(client, tokens)
            cart = await api.new_cart("takeaway")
            await api.add(cart["id"], "butter-chicken", 2)
            rb = (await api.confirm(cart["id"])).json()
            placed = (
                await api.place(cart["id"], rb["cart"]["version"], rb["confirmation_token"])
            ).json()
            await api.post(
                "/webhooks/razorpay/payment",
                {
                    "event_id": "evt_daily_1",
                    "order_number": placed["number"],
                    "amount_paise": placed["totals"]["total_paise"],
                    "status": "paid",
                },
                "gateway",
            )

            # n8n can read /reports/daily and /carts/abandoned, not place orders or read phones.
            report_resp = await api.get("/reports/daily", "n8n")
            assert report_resp.status_code == 200, report_resp.text
            report = report_resp.json()
            assert report["orders_count"] == 1
            assert report["paid_orders"] == 1
            assert report["test_revenue_paise"] == placed["totals"]["total_paise"]
            assert report["top_items"][0]["name_en"] == "Butter Chicken"
            assert report["top_items"][0]["qty"] == 2

            assert (await api.get("/carts/abandoned", "n8n")).status_code == 200
            target_resp = await api.get(f"/orders/{placed['id']}/whatsapp-target", "n8n")
            assert target_resp.status_code == 403
            assert (await api.post("/carts", {"channel": "takeaway"}, "n8n")).status_code == 403
    finally:
        await app.state.engine.dispose()


async def test_n8n_dedupe_and_hmac_signed_status_relay(api: Api, db: str) -> None:
    d1 = (await api.post("/webhooks/n8n/dedupe", {"event_id": "evt-n8n-1"}, "gateway")).json()
    d2 = (await api.post("/webhooks/n8n/dedupe", {"event_id": "evt-n8n-1"}, "gateway")).json()
    assert d1 == {"duplicate": False}
    assert d2 == {"duplicate": True}

    # Place an order and transition it so an order.status_changed outbox row is emitted.
    cart = await api.new_cart("takeaway")
    await api.add(cart["id"], "masala-chai", 1)
    rb = (await api.confirm(cart["id"])).json()
    order = (await api.place(cart["id"], rb["cart"]["version"], rb["confirmation_token"])).json()
    await api.post(
        f"/orders/{order['id']}/transitions",
        {"to": "accepted", "expected_version": 1},
        "gateway",
    )

    received: list[tuple[bytes, str | None]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        received.append((request.content, request.headers.get("x-orderbol-signature")))
        return httpx2.Response(200, json={"ok": True})

    secret = "n" * 48
    n8n_sink = HttpN8nSink(
        "http://n8n.local/webhook/order-status-notify",
        secret,
        transport=httpx2.MockTransport(handler),
    )
    engine = create_engine(db)
    try:
        stats = await relay_once(engine, publisher=None, sink=None, n8n_sink=n8n_sink)
        assert stats.published >= 1
        assert stats.failed == 0
        # Only order.status_changed is sent to the n8n order-status webhook.
        assert len(received) == 1
        raw_body, sig = received[0]
        assert sig == sign_webhook_body(raw_body, secret)
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
        assert payload["event_type"] == "order.status_changed"
        assert payload["payload"]["to"] == "accepted"
    finally:
        await n8n_sink.aclose()
        await engine.dispose()
