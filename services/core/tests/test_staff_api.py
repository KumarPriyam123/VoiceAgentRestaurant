"""Staff console API in core (P10): order listing/resync, concurrent transitions,
outbox event replay, call review flags, and owner dashboard summary."""

import asyncio
import datetime as dt
from typing import Any

from core_testkit import Api
from sqlalchemy import text, update

from orderbol_core.db import create_engine
from orderbol_core.schema import calls, orders


async def _place_order(
    api: Api, channel: str = "takeaway", table: int | None = None
) -> dict[str, Any]:
    cart = await api.new_cart(channel, table=table)
    await api.add(cart["id"], "butter-chicken", 1)
    await api.add(cart["id"], "garlic-naan", 2)
    rb = (await api.confirm(cart["id"])).json()
    resp = await api.place(cart["id"], rb["cart"]["version"], rb["confirmation_token"])
    assert resp.status_code == 201, resp.text
    order: dict[str, Any] = resp.json()
    return order


async def test_orders_list_filters_and_since_resync(api: Api, db: str) -> None:
    o1 = await _place_order(api, "dine_in", table=3)
    o2 = await _place_order(api, "takeaway")
    # Move o1 to accepted so statuses differ.
    t_resp = await api.post(
        f"/orders/{o1['id']}/transitions",
        {"to": "accepted", "expected_version": o1["version"]},
        "gateway",
    )
    assert t_resp.status_code == 200, t_resp.text
    o1_accepted = t_resp.json()

    # Non-staff callers are rejected.
    for caller in ("mcp", "agent", "voice"):
        assert (await api.get("/orders", caller)).status_code == 403

    all_orders = (await api.get("/orders", "gateway")).json()
    assert {o["id"] for o in all_orders["orders"]} == {o1["id"], o2["id"]}
    assert all("updated_at" in o for o in all_orders["orders"])

    accepted = (await api.get("/orders?status=accepted", "gateway")).json()["orders"]
    assert [o["id"] for o in accepted] == [o1["id"]]

    bad_filter = await api.get("/orders?status=bogus", "gateway")
    assert bad_filter.status_code == 422
    assert bad_filter.json()["error"]["code"] == "INVALID_STATUS_FILTER"

    # Push o2 updated_at earlier so `since` selects only o1_accepted.
    engine = create_engine(db)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(orders)
                .where(orders.c.id == o2["id"])
                .values(updated_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=10))
            )
    finally:
        await engine.dispose()

    since = (
        dt.datetime.fromisoformat(o1_accepted["updated_at"]) - dt.timedelta(seconds=2)
    ).isoformat()
    resync = (await api.get(f"/orders?since={since.replace('+', '%2B')}", "gateway")).json()
    assert [o["id"] for o in resync["orders"]] == [o1["id"]]


async def test_parallel_transitions_accept_one_and_reject_stale(api: Api) -> None:
    order = await _place_order(api)
    results = await asyncio.gather(
        *(
            api.post(
                f"/orders/{order['id']}/transitions",
                {"to": "accepted", "expected_version": 1},
                "gateway",
            )
            for _ in range(5)
        )
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409, 409, 409, 409]
    conflicts = [r.json()["error"] for r in results if r.status_code == 409]
    assert all(c["code"] == "VERSION_CONFLICT" for c in conflicts)
    assert all(c["details"]["current_version"] == 2 for c in conflicts)
    assert all(c["details"]["current_status"] == "accepted" for c in conflicts)


async def test_events_replay_returns_events_strictly_after_cursor(api: Api) -> None:
    assert (await api.get("/events", "agent")).status_code == 403
    o1 = await _place_order(api)
    first = (await api.get("/events?after_id=0", "gateway")).json()
    assert first["latest_event_id"] > 0
    cursor = first["latest_event_id"]

    await api.post(
        f"/orders/{o1['id']}/transitions",
        {"to": "accepted", "expected_version": 1},
        "gateway",
    )
    replay = (await api.get(f"/events?after_id={cursor}", "gateway")).json()
    assert len(replay["events"]) == 1
    assert replay["events"][0]["event_type"] == "order.status_changed"
    assert replay["events"][0]["event_id"] > cursor
    assert replay["latest_event_id"] == replay["events"][0]["event_id"]


async def test_call_flag_for_review_and_filter(api: Api) -> None:
    created = await api.post(
        "/calls", {"pipeline": "A", "channel": "dine_in", "table_number": 2}, "voice"
    )
    c1 = created.json()["call_id"]
    c2 = (await api.post("/calls", {"pipeline": "B", "channel": "takeaway"}, "voice")).json()[
        "call_id"
    ]

    # Only gateway can flag calls.
    assert (await api.patch(f"/calls/{c1}/flag", {"flagged": True}, "voice")).status_code == 403

    bad_note = await api.patch(
        f"/calls/{c1}/flag", {"flagged": True, "note": "bad\x00note"}, "gateway"
    )
    assert bad_note.status_code == 422

    flagged = await api.patch(
        f"/calls/{c1}/flag",
        {"flagged": True, "note": "Barge-in clipped the read-back"},
        "gateway",
    )
    assert flagged.status_code == 200, flagged.text
    body = flagged.json()
    assert body["flagged_for_review"] is True
    assert body["review_note"] == "Barge-in clipped the read-back"
    assert body["flagged_at"] is not None

    only_flagged = (await api.get("/calls?flagged=true", "gateway")).json()["calls"]
    assert [c["id"] for c in only_flagged] == [c1]
    only_unflagged = (await api.get("/calls?flagged=false", "gateway")).json()["calls"]
    assert [c["id"] for c in only_unflagged] == [c2]

    cleared = (await api.patch(f"/calls/{c1}/flag", {"flagged": False}, "gateway")).json()
    assert cleared["flagged_for_review"] is False
    assert cleared["review_note"] is None
    assert cleared["flagged_at"] is None


async def test_dashboard_summary_aggregates_today_orders_and_test_revenue(
    api: Api, db: str
) -> None:
    assert (await api.get("/dashboard/summary", "mcp")).status_code == 403
    o1 = await _place_order(api)
    o2 = await _place_order(api)
    o3 = await _place_order(api)
    # Mark o1 paid and o3 cancelled.
    wh = await api.post(
        "/webhooks/razorpay/payment",
        {
            "event_id": "evt_dash_paid_1",
            "order_number": o1["number"],
            "amount_paise": o1["totals"]["total_paise"],
            "status": "paid",
        },
        "gateway",
    )
    assert wh.status_code == 200, wh.text
    c_resp = await api.post(
        f"/orders/{o3['id']}/transitions",
        {"to": "cancelled", "expected_version": 1},
        "gateway",
    )
    assert c_resp.status_code == 200, c_resp.text

    # Add a consented call with latency marks and one call from yesterday (ignored in calls_today).
    today_call = (
        await api.post("/calls", {"pipeline": "A", "channel": "takeaway"}, "voice")
    ).json()["call_id"]
    await api.post(f"/calls/{today_call}/consent", {}, "voice")
    await api.post(
        f"/calls/{today_call}/marks",
        {"turn": 1, "marks": {"speech_end": 1000, "stt_final": 1350}},
        "voice",
    )
    old_call = (await api.post("/calls", {"pipeline": "A", "channel": "takeaway"}, "voice")).json()[
        "call_id"
    ]
    engine = create_engine(db)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(calls)
                .where(calls.c.id == old_call)
                .values(started_at=dt.datetime.now(dt.UTC) - dt.timedelta(days=2))
            )
            row = (await conn.execute(text("SELECT now() AT TIME ZONE 'Asia/Kolkata'"))).scalar()
            assert row is not None
    finally:
        await engine.dispose()

    summary = (await api.get("/dashboard/summary", "gateway")).json()
    assert summary["orders_today"] == 3
    assert summary["paid_orders_today"] == 1
    assert summary["test_revenue_paise_today"] == o1["totals"]["total_paise"]
    assert (
        summary["gross_orders_paise_today"]
        == o1["totals"]["total_paise"] + o2["totals"]["total_paise"]
    )
    assert summary["by_status"] == {"placed": 2, "cancelled": 1}
    assert summary["calls_today"] == 1
    assert summary["latency_ms"]["stt_ms"] == {"n": 1, "p50": 350.0, "p95": 350.0}
