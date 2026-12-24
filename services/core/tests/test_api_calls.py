"""Calls API (P06): consent before storage (I7), transcripts, latency marks and
the call log's per-stage percentiles, retention."""

import asyncio
import datetime as dt
from typing import Any

from core_testkit import Api
from sqlalchemy import text, update

from orderbol_core.db import create_engine
from orderbol_core.schema import calls
from orderbol_core.store.calls import CallRow, latency_summary, nearest_rank, stage_durations


async def _call(api: Api, **body: Any) -> str:
    resp = await api.post(
        "/calls", {"pipeline": "A", "channel": "dine_in", "table_number": 4, **body}, "voice"
    )
    assert resp.status_code == 201, resp.text
    call_id: str = resp.json()["call_id"]
    return call_id


async def test_nothing_is_stored_before_the_recording_notice_has_played(api: Api) -> None:
    call_id = await _call(api)
    turn = {"role": "guest", "text": "ek masala chai"}
    marks = {"turn": 1, "marks": {"speech_end": 1000, "stt_final": 1300}}
    for path, body in (
        (f"/calls/{call_id}/turns", turn),
        (f"/calls/{call_id}/marks", marks),
        (f"/calls/{call_id}/end", {"outcome": "hangup", "recording_path": f"{call_id}/guest.wav"}),
    ):
        resp = await api.post(path, body, "voice")
        assert resp.status_code == 409, (path, resp.text)
        assert resp.json()["error"]["code"] == "CONSENT_REQUIRED"

    assert (await api.post(f"/calls/{call_id}/consent", {}, "voice")).status_code == 204
    assert (await api.post(f"/calls/{call_id}/turns", turn, "voice")).json() == {"seq": 1}
    reply = {"role": "assistant", "text": "Ek masala chai, aur kuch?"}
    assert (await api.post(f"/calls/{call_id}/turns", reply, "voice")).json() == {"seq": 2}
    assert (await api.post(f"/calls/{call_id}/marks", marks, "voice")).status_code == 204
    end = {"outcome": "no_order", "recording_path": f"{call_id}/guest.wav"}
    assert (await api.post(f"/calls/{call_id}/end", end, "voice")).status_code == 204

    detail = (await api.get(f"/calls/{call_id}", "gateway")).json()
    assert detail["consent_played"] is True
    assert detail["table_number"] == 4
    assert detail["outcome"] == "no_order"
    assert [t["role"] for t in detail["transcript"]] == ["guest", "assistant"]
    assert detail["latency_marks"] == [
        {"turn": 1, "truncated": False, "speech_end": 1000.0, "stt_final": 1300.0}
    ]
    # an ended call takes nothing more
    late = await api.post(f"/calls/{call_id}/turns", turn, "voice")
    assert late.json()["error"]["code"] == "CALL_ENDED"


async def test_the_call_log_shows_cost_and_test_script(api: Api) -> None:
    call_id = await _call(api, script_id="S03")
    assert (await api.post(f"/calls/{call_id}/consent", {}, "voice")).status_code == 204
    end = {"outcome": "no_order", "cost_estimate_paise": 412}
    assert (await api.post(f"/calls/{call_id}/end", end, "voice")).status_code == 204
    other = await _call(api)
    rows = {c["id"]: c for c in (await api.get("/calls", "gateway")).json()["calls"]}
    assert (rows[call_id]["cost_estimate_paise"], rows[call_id]["script_id"]) == (412, "S03")
    assert (rows[other]["cost_estimate_paise"], rows[other]["script_id"]) == (None, None)
    bad = await api.post(
        "/calls", {"pipeline": "B", "channel": "takeaway", "script_id": "a b"}, "voice"
    )
    assert bad.status_code == 422


async def test_phone_calls_can_be_told_from_calls_in_the_browser(api: Api) -> None:
    browser = await _call(api)
    phone = await _call(api, channel="takeaway", table_number=None, line="phone")
    for line, call_id, ms in (("browser", browser, 300), ("phone", phone, 900)):
        await api.post(f"/calls/{call_id}/consent", {}, "voice")
        marks = {"turn": 1, "marks": {"speech_end": 0, "stt_final": ms}}
        await api.post(f"/calls/{call_id}/marks", marks, "voice")
        log = (await api.get(f"/calls?line={line}", "gateway")).json()
        assert [(c["id"], c["line"]) for c in log["calls"]] == [(call_id, line)]
        assert log["latency_ms"]["stt_ms"]["p50"] == ms  # each line has its own figures
    assert len((await api.get("/calls", "gateway")).json()["calls"]) == 2
    assert (await api.get("/calls?line=fax", "gateway")).status_code == 422
    fax = await api.post("/calls", {"pipeline": "A", "channel": "takeaway", "line": "fax"}, "voice")
    assert fax.status_code == 422


async def test_only_voice_records_and_staff_read(api: Api) -> None:
    body = {"pipeline": "A", "channel": "takeaway"}
    assert (await api.post("/calls", body, "agent")).status_code == 403
    assert (await api.post("/calls", body, "gateway")).status_code == 403
    assert (await api.get("/calls", "mcp")).status_code == 403
    bad_path = {"outcome": "hangup", "recording_path": "../../etc/passwd"}
    call_id = await _call(api)
    assert (await api.post(f"/calls/{call_id}/end", bad_path, "voice")).status_code == 422
    unknown = await api.post("/calls", {**body, "channel": "dine_in", "table_number": 998}, "voice")
    assert unknown.json()["error"]["code"] == "UNKNOWN_TABLE"


async def test_concurrent_turns_get_distinct_sequence_numbers(api: Api) -> None:
    call_id = await _call(api)
    await api.post(f"/calls/{call_id}/consent", {}, "voice")
    results = await asyncio.gather(
        *(
            api.post(f"/calls/{call_id}/turns", {"role": "guest", "text": f"t{i}"}, "voice")
            for i in range(8)
        )
    )
    assert sorted(r.json()["seq"] for r in results) == list(range(1, 9))


def test_stage_durations_are_measured_from_the_end_of_speech() -> None:
    marks = {
        "speech_end": 5000,
        "stt_final": 5320,
        "llm_first_text": 6100,
        "tts_first_audio": 6400,
        "first_audio_played": 6550,
    }
    assert stage_durations(marks) == {
        "stt_ms": 320.0,
        "llm_first_text_ms": 1100.0,
        "tts_first_audio_ms": 1400.0,
        "first_audio_played_ms": 1550.0,
    }
    assert stage_durations({"stt_final": 10}) == {}  # no speech end, no stages
    assert stage_durations({"speech_end": 10, "stt_final": 5}) == {}  # out of order: dropped


def test_latency_summary_uses_nearest_rank_percentiles() -> None:
    def row(*stt: int) -> CallRow:
        return CallRow(
            id=None,  # type: ignore[arg-type]
            pipeline="A",
            channel="takeaway",
            table_number=None,
            started_at=dt.datetime(2026, 12, 9, tzinfo=dt.UTC),
            ended_at=None,
            consent_played=True,
            outcome=None,
            cart_id=None,
            recording_path=None,
            latency_marks=[{"speech_end": 0, "stt_final": ms} for ms in stt],
            turns=0,
            cost_estimate_paise=None,
            script_id=None,
            line="browser",
        )

    summary = latency_summary([row(*range(100, 1100, 100)), row(2000)])
    assert summary["stt_ms"] == {"n": 11, "p50": 600.0, "p95": 2000.0}
    assert summary["first_audio_played_ms"] == {"n": 0, "p50": None, "p95": None}
    assert nearest_rank([3.0, 1.0, 2.0], 0.5) == 2.0


async def test_call_log_lists_calls_with_stage_percentiles(api: Api) -> None:
    for stt in (300, 500):
        call_id = await _call(api)
        await api.post(f"/calls/{call_id}/consent", {}, "voice")
        marks = {"turn": 1, "marks": {"speech_end": 1000, "stt_final": 1000 + stt}}
        await api.post(f"/calls/{call_id}/marks", marks, "voice")
    log = (await api.get("/calls?limit=10", "gateway")).json()
    assert len(log["calls"]) == 2
    assert log["latency_ms"]["stt_ms"] == {"n": 2, "p50": 300.0, "p95": 500.0}


async def test_retention_deletes_old_calls_and_their_transcripts(api: Api, db: str) -> None:
    old = await _call(api)
    new = await _call(api)
    for call_id in (old, new):
        await api.post(f"/calls/{call_id}/consent", {}, "voice")
        await api.post(f"/calls/{call_id}/turns", {"role": "guest", "text": "hi"}, "voice")
    await api.post(
        f"/calls/{old}/end", {"outcome": "hangup", "recording_path": f"{old}/guest.wav"}, "voice"
    )
    engine = create_engine(db)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(calls)
                .where(calls.c.id == old)
                .values(started_at=dt.datetime.now(dt.UTC) - dt.timedelta(days=31))
            )
        resp = await api.post("/calls/retention", {}, "voice")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["deleted_calls"] == 1
        assert body["recording_paths"] == [f"{old}/guest.wav"]
        async with engine.connect() as conn:
            left = (
                await conn.execute(text("SELECT call_id::text FROM app.transcript_turns"))
            ).scalars()
            assert set(left) == {new}
    finally:
        await engine.dispose()
    assert (await api.get(f"/calls/{old}", "gateway")).status_code == 404


async def test_a_finished_call_gets_one_summary(api: Api) -> None:
    line = {"item": "summary_in", "engine": "gpt-6-luna", "quantity": 10, "unit": "tokens"}
    body = {
        "summary": "Wanted two butter naan; the order was placed.",
        "usage": {"prices_as_of": "2026-12-16", "usd_inr": 93.0, "lines": [{**line, "inr": 0.1}]},
        "cost_estimate_paise": 11,
    }
    call_id = await _call(api)
    await api.post(f"/calls/{call_id}/consent", {}, "voice")
    path = f"/calls/{call_id}/summary"
    early = await api.put(path, body, "voice")
    assert (early.status_code, early.json()["error"]["code"]) == (409, "CALL_NOT_ENDED")

    await api.post(f"/calls/{call_id}/end", {"outcome": "placed"}, "voice")
    assert (await api.put(path, body, "gateway")).status_code == 403
    assert (await api.put(path, body, "voice")).status_code == 204
    again = {**body, "summary": "something else", "cost_estimate_paise": 99}
    assert (await api.put(path, again, "voice")).status_code == 204

    call = (await api.get(f"/calls/{call_id}", "gateway")).json()
    assert call["summary"] == body["summary"]
    assert call["cost_estimate_paise"] == 11
    assert call["usage"]["lines"] == [{**line, "inr": 0.1}]


async def test_a_call_without_consent_gets_no_summary(api: Api) -> None:
    call_id = await _call(api)
    await api.post(f"/calls/{call_id}/end", {"outcome": "hangup"}, "voice")
    usage = {"prices_as_of": "2026-12-16", "usd_inr": 93.0, "lines": []}
    refused = await api.put(f"/calls/{call_id}/summary", {"summary": "x", "usage": usage}, "voice")
    assert refused.json()["error"]["code"] == "CONSENT_REQUIRED"
