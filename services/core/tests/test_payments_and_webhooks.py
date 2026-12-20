"""Razorpay payment webhooks, idempotency, concurrency and notification tracking (I2, I6, I8)."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest
from core_testkit import Api, fetch_outbox


async def _place_sample_order(api: Api) -> dict[str, object]:
    cart = await api.new_cart(channel="takeaway")
    await api.add(cart["id"], "butter-naan", qty=2)
    rb = (await api.confirm(cart["id"])).json()
    resp = await api.place(cart["id"], rb["cart"]["version"], rb["confirmation_token"])
    assert resp.status_code == 201
    return dict(resp.json())


@pytest.mark.pg
async def test_payment_webhook_marks_paid_once_and_replays_change_nothing(
    api: Api, db: str
) -> None:
    order = await _place_sample_order(api)
    total = order["totals"]["total_paise"]  # type: ignore[index]
    payload = {
        "source": "razorpay",
        "event_id": "evt_pay_001",
        "order_number": order["number"],
        "payment_link_id": "plink_test_001",
        "payment_id": "pay_test_001",
        "amount_paise": total,
        "status": "paid",
    }

    first = await api.post("/webhooks/razorpay/payment", payload, caller="gateway")
    assert first.status_code == 200
    assert first.json()["duplicate"] is False
    assert first.json()["changed"] is True
    assert first.json()["order"]["payment_status"] == "paid"
    assert first.json()["order"]["version"] == 2

    # Replay the exact same webhook event id.
    replay = await api.post("/webhooks/razorpay/payment", payload, caller="gateway")
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True
    assert replay.json()["changed"] is False
    assert replay.json()["order"]["version"] == 2

    # A second webhook with a different event id for the already-paid order is also a no-op.
    second = await api.post(
        "/webhooks/razorpay/payment",
        {**payload, "event_id": "evt_pay_002"},
        caller="gateway",
    )
    assert second.status_code == 200
    assert second.json()["duplicate"] is False
    assert second.json()["changed"] is False
    assert second.json()["order"]["version"] == 2

    paid_events = [e for e in await fetch_outbox(db) if e["event_type"] == "order.paid"]
    assert len(paid_events) == 1
    assert paid_events[0]["payload"]["number"] == order["number"]
    assert paid_events[0]["payload"]["total_paise"] == total


@pytest.mark.pg
async def test_parallel_payment_webhooks_update_order_exactly_once(api: Api, db: str) -> None:
    order = await _place_sample_order(api)
    total = order["totals"]["total_paise"]  # type: ignore[index]

    async def send(i: int) -> dict[str, object]:
        resp = await api.post(
            "/webhooks/razorpay/payment",
            {
                "source": "razorpay",
                "event_id": f"evt_race_{i % 3}",  # mix of duplicate and distinct event ids
                "order_number": order["number"],
                "payment_link_id": "plink_race",
                "payment_id": f"pay_race_{i}",
                "amount_paise": total,
                "status": "paid",
            },
            caller="gateway",
        )
        assert resp.status_code == 200
        return dict(resp.json())

    results = await asyncio.gather(*(send(i) for i in range(10)))
    assert sum(1 for r in results if r["changed"]) == 1

    paid_events = [e for e in await fetch_outbox(db) if e["event_type"] == "order.paid"]
    assert len(paid_events) == 1


@pytest.mark.pg
async def test_payment_amount_mismatch_is_refused(api: Api) -> None:
    order = await _place_sample_order(api)
    total: int = order["totals"]["total_paise"]  # type: ignore[index]

    bad = await api.post(
        "/webhooks/razorpay/payment",
        {
            "source": "razorpay",
            "event_id": "evt_bad_amt",
            "order_number": order["number"],
            "payment_link_id": "plink_bad",
            "payment_id": "pay_bad",
            "amount_paise": total - 100,
            "status": "paid",
        },
        caller="gateway",
    )
    assert bad.status_code == 409
    assert bad.json()["error"]["code"] == "AMOUNT_MISMATCH"

    current = (await api.get(f"/orders/{order['id']}")).json()
    assert current["payment_status"] == "pending"


@pytest.mark.pg
async def test_payment_link_and_notification_markers_are_idempotent(api: Api) -> None:
    order = await _place_sample_order(api)
    exp = (dt.datetime.now(dt.UTC) + dt.timedelta(minutes=30)).isoformat()

    first = await api.post(
        f"/orders/{order['id']}/payment-link",
        {
            "payment_link_id": "plink_first",
            "payment_link_url": "https://rzp.io/i/first123",
            "expires_at": exp,
        },
        caller="gateway",
    )
    assert first.status_code == 200
    assert first.json()["created"] is True

    second = await api.post(
        f"/orders/{order['id']}/payment-link",
        {
            "payment_link_id": "plink_second",
            "payment_link_url": "https://rzp.io/i/second456",
            "expires_at": exp,
        },
        caller="gateway",
    )
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["payment_link_id"] == "plink_first"
    assert second.json()["payment_link_url"] == "https://rzp.io/i/first123"

    n1 = await api.post(
        f"/orders/{order['id']}/notifications", {"kind": "placed"}, caller="gateway"
    )
    n2 = await api.post(
        f"/orders/{order['id']}/notifications", {"kind": "placed"}, caller="gateway"
    )
    assert n1.json()["newly_marked"] is True
    assert n2.json()["newly_marked"] is False
