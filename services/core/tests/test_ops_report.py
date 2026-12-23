"""P12: what a call used is stored with it, the alert rules, and one trace from an order
to its delivery."""

import datetime as dt
import secrets
import uuid
from typing import Any

import httpx2
import pytest
from core_testkit import Api, execute, fetch_all
from sqlalchemy import func, select, update

from orderbol_core.db import create_engine
from orderbol_core.main import create_app
from orderbol_core.relay import HttpGatewaySink, relay_once
from orderbol_core.schema import calls, events_outbox
from orderbol_core.settings import Settings
from orderbol_core.store.menu import get_restaurant
from orderbol_core.store.ops import AlertLimits, OpsReport, ops_report
from pycommon.log import call_id_var

pytestmark = pytest.mark.pg

LIMITS = AlertLimits(
    window=dt.timedelta(minutes=60), error_rate=0.2, voice_p95_ms=3000, daily_spend_paise=20_000
)
USAGE = {
    "prices_as_of": "2026-12-16",
    "usd_inr": 93.0431,
    "lines": [
        {
            "item": "speech_to_text",
            "engine": "scribe_v3",
            "quantity": 42.5,
            "unit": "seconds",
            "inr": 0.275,
        },
        {
            "item": "text_to_speech",
            "engine": "new-model",
            "quantity": 310,
            "unit": "characters",
            "inr": None,
        },
    ],
}


async def _call(
    api: Api,
    *,
    outcome: str = "placed",
    waits: tuple[int, ...] = (),
    paise: int | None = 100,
    usage: Any = None,
) -> str:
    resp = await api.post("/calls", {"pipeline": "A", "channel": "takeaway"}, "voice")
    call_id: str = resp.json()["call_id"]
    await api.post(f"/calls/{call_id}/consent", {}, "voice")
    for turn, ms in enumerate(waits, start=1):
        marks = {"speech_end": 1000, "first_audio_played": 1000 + ms}
        resp = await api.post(f"/calls/{call_id}/marks", {"turn": turn, "marks": marks}, "voice")
        assert resp.status_code == 204, resp.text
    end = {"outcome": outcome, "cost_estimate_paise": paise, "usage": usage}
    resp = await api.post(f"/calls/{call_id}/end", end, "voice")
    assert resp.status_code == 204, resp.text
    return call_id


async def _report(dsn: str, limits: AlertLimits = LIMITS) -> OpsReport:
    engine = create_engine(dsn)
    try:
        async with engine.connect() as conn:
            restaurant = await get_restaurant(conn, slug="chulha-and-co")
            return await ops_report(conn, restaurant, limits)
    finally:
        await engine.dispose()


async def test_what_a_call_used_is_stored_and_shown(api: Api) -> None:
    call_id = await _call(api, usage=USAGE)
    detail = (await api.get(f"/calls/{call_id}", "gateway")).json()
    assert detail["usage"] == USAGE
    unmeasured = await _call(api)
    assert (await api.get(f"/calls/{unmeasured}", "gateway")).json()["usage"] is None


async def test_a_quiet_hour_raises_nothing(api: Api, db: str) -> None:
    # One failed call out of one is 100 %, and says nothing.
    await _call(api, outcome="error", waits=(9000,))
    report = await _report(db)
    assert (report.calls, report.failed_calls, report.turns) == (1, 1, 1)
    assert report.alerts == ()


async def test_failed_and_lost_calls_raise_one_alert_per_hour(api: Api, db: str) -> None:
    for _ in range(4):
        await _call(api)
    await _call(api, outcome="error")
    assert (await _report(db)).alerts == ()  # 1 of 5 is the limit, not over it

    # A call that started long ago and never reported its end: its voice service died.
    lost = (await api.post("/calls", {"pipeline": "A", "channel": "takeaway"}, "voice")).json()
    started = func.now() - dt.timedelta(minutes=80)
    await execute(
        db,
        update(calls).where(calls.c.id == uuid.UUID(lost["call_id"])).values(started_at=started),
    )
    # A call still running is not a failure.
    await api.post("/calls", {"pipeline": "A", "channel": "takeaway"}, "voice")

    first, second = await _report(db), await _report(db)
    assert (first.calls, first.failed_calls) == (6, 2)
    [alert] = first.alerts
    assert alert.code == "call_errors"
    assert "2 of 6 calls failed" in alert.text
    if first.alerts != second.alerts:  # the hour turned between the two
        assert second.alerts[0].event_id != alert.event_id


async def test_slow_answers_raise_an_alert(api: Api, db: str) -> None:
    await _call(api, waits=(1200,) * 9)
    await _call(api, waits=(5000,) * 2)
    [alert] = (await _report(db)).alerts
    assert alert.code == "voice_latency"
    assert "5.0 s" in alert.text


async def test_spend_over_the_limit_names_the_day_and_what_it_leaves_out(api: Api, db: str) -> None:
    await _call(api, paise=15_000)
    await _call(api, paise=5_000)
    assert (await _report(db)).alerts == ()
    await _call(api, paise=1)
    await _call(api, paise=None)
    report = await _report(db)
    assert (report.spend_today_paise, report.unpriced_calls_today) == (20_001, 1)
    [alert] = report.alerts
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
    assert alert.event_id == f"ops:daily_spend:{today}"
    assert "₹200.01" in alert.text
    assert "1 more calls have no cost estimate" in alert.text


async def test_only_the_gateway_and_n8n_may_ask(api: Api, make_settings: Any, db: str) -> None:
    assert (await api.get("/reports/ops", "gateway")).status_code == 200
    for caller in ("agent", "mcp", "voice"):
        assert (await api.get("/reports/ops", caller)).status_code == 403

    settings: Settings = make_settings(db)
    token = secrets.token_hex(24)
    app = create_app(
        settings.model_copy(
            update={"internal_token_n8n": type(settings.internal_token_mcp)(token)}
        ),
        embedder=None,
    )
    try:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(base_url="http://core", transport=transport) as client:
            headers = {"Authorization": f"Bearer {token}"}
            body = (await client.get("/reports/ops", headers=headers)).json()
        assert body["alerts"] == []
        assert body["window_minutes"] == 60
    finally:
        await app.state.engine.dispose()


async def test_an_order_and_its_delivery_are_one_trace(
    api: Api, db: str, exported_spans: Any
) -> None:
    call_id = str(uuid.uuid4())
    cart = await api.new_cart()
    await api.add(cart["id"], "masala-chai")
    confirmed = (await api.confirm(cart["id"])).json()
    trace_id = "ab" * 16
    headers = {
        **api.headers(),
        "traceparent": f"00-{trace_id}-{'cd' * 8}-01",
        "x-call-id": call_id,
    }
    body = {
        "cart_id": cart["id"],
        "cart_version": confirmed["cart"]["version"],
        "confirmation_token": confirmed["confirmation_token"],
        "idempotency_key": secrets.token_hex(12),
    }
    assert (await api.client.post("/orders", json=body, headers=headers)).status_code == 201

    row = select(events_outbox.c.traceparent, events_outbox.c.call_id).where(
        events_outbox.c.event_type == "order.placed"
    )
    [stored] = await fetch_all(db, row)
    assert trace_id in stored.traceparent
    assert stored.call_id == call_id

    asked: list[httpx2.Request] = []

    def gateway(request: httpx2.Request) -> httpx2.Response:
        asked.append(request)
        return httpx2.Response(200, json={})

    engine = create_engine(db)
    sink = HttpGatewaySink("http://gateway", "t", transport=httpx2.MockTransport(gateway))
    token = call_id_var.set(None)
    try:
        await relay_once(engine, publisher=None, sink=sink)
    finally:
        call_id_var.reset(token)
        await sink.aclose()
        await engine.dispose()

    [request] = asked
    assert trace_id in request.headers["traceparent"]
    assert request.headers["x-call-id"] == call_id
    in_trace = [s for s in exported_spans.spans if f"{s.context.trace_id:032x}" == trace_id]
    assert len(in_trace) >= 2  # the request to core, and the delivery
    assert all(s.attributes["call_id"] == call_id for s in in_trace)
