"""The public demo (P14): no call without a pass, short calls, and deleting a call.

Failure mode guarded against: a public page that lets anyone use the paid engines, or
that leaves behind a guest's voice after they asked for it to be deleted.
"""

import secrets
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from voice_testkit import Guest, serve, settings
from websockets.exceptions import ConnectionClosed

from orderbol_voice.clients import ServiceError
from orderbol_voice.fakes import FakeAgent, FakeCalls, FakeStt, FakeTts
from orderbol_voice.main import DEMO_CALL_S, NO_PASS, TRY_AGAIN_LATER, create_app
from orderbol_voice.retention import CallGoingOnError, forget_call
from orderbol_voice.storage import RecordingStore
from orderbol_voice.vad import EnergyVad


def _app(
    tmp_path: Path,
    calls: FakeCalls,
    agent: FakeAgent | None = None,
    stt: FakeStt | None = None,
    **overrides: Any,
) -> Any:
    return create_app(
        settings(tmp_path, **overrides),
        stt=stt or FakeStt(),
        tts=FakeTts(),
        agent=agent or FakeAgent(),
        calls=calls,
        vad=EnergyVad,
    )


async def _refused(base: str, demo_pass: str | None = None) -> int | None:
    async with Guest.call(base, demo_pass=demo_pass) as guest:
        with pytest.raises(ConnectionClosed) as closed:
            await guest.until("session")
    assert closed.value.rcvd is not None
    return closed.value.rcvd.code


async def test_a_pass_opens_one_short_call(tmp_path: Path) -> None:
    calls, stt = FakeCalls(), FakeStt()
    calls.passes = {"good-pass"}
    app = _app(tmp_path, calls, stt=stt, demo_mode=True, call_max_seconds=900)
    async with serve(app) as base:
        assert await _refused(base) == NO_PASS
        assert await _refused(base, demo_pass="guessed") == NO_PASS
        async with Guest.call(base, demo_pass="good-pass") as guest:
            session = await guest.until("session")
            assert session["max_call_s"] == DEMO_CALL_S
        assert await _refused(base, demo_pass="good-pass") == NO_PASS
    assert len(calls.calls) == 1  # a refused call leaves nothing behind


async def test_without_core_nobody_gets_in(tmp_path: Path) -> None:
    class Down(FakeCalls):
        async def redeem_pass(self, token: str) -> None:
            raise ServiceError("demo pass: ConnectError")

    async with serve(_app(tmp_path, Down(), demo_mode=True)) as base:
        assert await _refused(base, demo_pass="good-pass") == TRY_AGAIN_LATER


async def test_a_busy_service_does_not_use_up_the_pass(tmp_path: Path) -> None:
    calls = FakeCalls()
    calls.passes = {"one", "two"}
    async with (
        serve(_app(tmp_path, calls, demo_mode=True, voice_max_sessions=1)) as base,
        Guest.call(base, demo_pass="one") as first,
    ):
        await first.until("session")
        assert await _refused(base, demo_pass="two") == TRY_AGAIN_LATER
    assert calls.passes == {"two"}


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


async def _finished(calls: FakeCalls, root: Path) -> str:
    call_id = await calls.create(pipeline="A", channel="takeaway", table_number=None)
    await calls.consent(call_id)
    await calls.end(call_id, outcome="no_order", cart_id=None, recording_path=call_id)
    (root / call_id).mkdir()
    (root / call_id / "guest.wav").write_bytes(b"x")
    return call_id


async def test_a_guest_can_have_a_call_deleted_everywhere(tmp_path: Path) -> None:
    calls, agent = FakeCalls(), FakeAgent()
    mine, other = await _finished(calls, tmp_path), await _finished(calls, tmp_path)
    token = secrets.token_hex(24)
    app = _app(tmp_path, calls, agent, internal_token_gateway=token)
    with TestClient(app) as http:
        assert http.delete(f"/internal/calls/{mine}").status_code == 401
        http.headers["authorization"] = f"Bearer {token}"
        assert http.delete(f"/internal/calls/{mine}").status_code == 204
        assert http.delete(f"/internal/calls/{mine}").status_code == 404
        assert http.delete("/internal/calls/not-an-id").status_code == 422
        going_on = await calls.create(pipeline="A", channel="takeaway", table_number=None)
        assert http.delete(f"/internal/calls/{going_on}").status_code == 409
    assert set(calls.calls) == {other, going_on}
    assert agent.forgotten == [f"call:{mine}"]
    assert _names(tmp_path) == [other]


async def test_a_deletion_that_failed_can_be_tried_again(tmp_path: Path) -> None:
    class AgentDown(FakeAgent):
        async def forget(self, thread_id: str) -> None:
            raise ServiceError("forget: ConnectError")

    calls, store = FakeCalls(), RecordingStore(tmp_path)
    call_id = await _finished(calls, tmp_path)
    with pytest.raises(ServiceError):
        await forget_call(calls, AgentDown(), store, call_id)
    assert call_id in calls.calls  # still there, so the guest is not told it is gone
    assert await forget_call(calls, FakeAgent(), store, call_id)
    assert not await forget_call(calls, FakeAgent(), store, call_id)

    going_on = await calls.create(pipeline="A", channel="takeaway", table_number=None)
    with pytest.raises(CallGoingOnError):
        await forget_call(calls, FakeAgent(), store, going_on)
