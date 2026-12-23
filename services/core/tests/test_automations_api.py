"""Core P11 automation rules: daily report, n8n's caller scope, event deduplication,
and the HMAC-signed outbox relay to n8n."""

import json
import secrets
from typing import Any

import httpx2
from core_testkit import Api

from orderbol_core.db import create_engine
from orderbol_core.main import create_app
from orderbol_core.relay import HttpN8nSink, relay_once, sign_webhook_body
from orderbol_core.settings import Settings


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

            # n8n can read /reports/daily, not place orders or read phones.
            report_resp = await api.get("/reports/daily", "n8n")
            assert report_resp.status_code == 200, report_resp.text
            report = report_resp.json()
            assert report["orders_count"] == 1
            assert report["paid_orders"] == 1
            assert report["test_revenue_paise"] == placed["totals"]["total_paise"]
            assert report["top_items"][0]["name_en"] == "Butter Chicken"
            assert report["top_items"][0]["qty"] == 2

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
