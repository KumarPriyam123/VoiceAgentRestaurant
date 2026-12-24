"""The public demo (P14): who may call, how often, what a day may cost, and a guest's
right to have their data deleted.

Failure mode guarded against: strangers draining the paid APIs through a public link.
"""

import asyncio
import datetime as dt
import uuid
from collections import Counter
from typing import Any

from core_testkit import Api, execute, fetch_all
from sqlalchemy import func, insert, select, update

from orderbol_core.schema import (
    calls,
    carts,
    demo_invites,
    demo_passes,
    guest_contacts,
    orders,
    transcript_turns,
)
from orderbol_core.store.demo import CODE_LENGTH, new_code


async def _invite(api: Api, **body: Any) -> tuple[str, str]:
    resp = await api.post("/demo/invites", {"label": "a friend", **body}, "gateway")
    assert resp.status_code == 201, resp.text
    return resp.json()["id"], resp.json()["code"]


async def _pass(api: Api, code: str) -> Any:
    return await api.post("/demo/passes", {"code": code}, "gateway")


async def _redeem(api: Api, token: str) -> int:
    resp = await api.post("/demo/passes/redeem", {"token": token}, "voice")
    return resp.status_code


def _code(resp: Any) -> str:
    code: str = resp.json()["error"]["code"]
    return code


def test_codes_are_long_random_and_easy_to_type() -> None:
    codes = {new_code() for _ in range(200)}
    assert len(codes) == 200
    for code in codes:
        assert len(code.replace("-", "")) == CODE_LENGTH
        assert not set(code) & set("01ILO")


async def test_an_invite_buys_one_call_per_pass(api: Api, db: str) -> None:
    _, code = await _invite(api)
    # as people type it: lower case, spaces instead of dashes
    resp = await _pass(api, code.lower().replace("-", " "))
    assert resp.status_code == 201, resp.text
    token = resp.json()["token"]
    assert await _redeem(api, token) == 204
    assert await _redeem(api, token) == 403

    # neither the code nor the pass can be read from the database
    [invite] = await fetch_all(db, select(demo_invites))
    [used] = await fetch_all(db, select(demo_passes))
    assert code not in str(invite)
    assert token not in str(used)
    [listed] = (await api.get("/demo/invites", "gateway")).json()["invites"]
    assert (listed["label"], listed["calls_today"], listed["revoked"]) == ("a friend", 1, False)
    assert "code" not in listed


async def test_unknown_expired_and_revoked_invites_are_refused(api: Api, db: str) -> None:
    for bad in ("AAAA-BBBB-CCCC", "' OR 1=1 --", "----"):
        assert _code(await _pass(api, bad)) == "INVITE_INVALID"
    old, old_code = await _invite(api)
    yesterday = dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
    await execute(
        db, update(demo_invites).where(demo_invites.c.id == old).values(expires_at=yesterday)
    )
    assert _code(await _pass(api, old_code)) == "INVITE_INVALID"

    invite, code = await _invite(api)
    token = (await _pass(api, code)).json()["token"]
    assert (await api.delete(f"/demo/invites/{invite}", "gateway")).status_code == 204
    assert _code(await _pass(api, code)) == "INVITE_INVALID"
    assert await _redeem(api, token) == 403  # a pass issued before no longer works either


async def test_a_pass_expires_and_then_does_not_count(api: Api, db: str) -> None:
    _, code = await _invite(api, calls_per_day=1)
    token = (await _pass(api, code)).json()["token"]
    assert _code(await _pass(api, code)) == "INVITE_USED_UP"
    past = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
    await execute(db, update(demo_passes).values(expires_at=past))
    assert await _redeem(api, token) == 403
    assert (await _pass(api, code)).status_code == 201


async def test_many_requests_at_once_get_no_more_than_the_code_allows(api: Api) -> None:
    _, code = await _invite(api, calls_per_day=3)
    answers = await asyncio.gather(*(_pass(api, code) for _ in range(12)))
    assert Counter(r.status_code for r in answers) == {201: 3, 429: 9}
    token = next(r.json()["token"] for r in answers if r.status_code == 201)
    redeemed = await asyncio.gather(*(_redeem(api, token) for _ in range(8)))
    assert Counter(redeemed) == {204: 1, 403: 7}


async def _spent(db: str, paise: int | None, *, days_ago: int = 0) -> None:
    restaurant = select(carts.c.restaurant_id).limit(1).scalar_subquery()
    await execute(
        db,
        insert(calls).values(
            id=uuid.uuid4(),
            restaurant_id=restaurant,
            pipeline="A",
            channel="takeaway",
            started_at=dt.datetime.now(dt.UTC) - dt.timedelta(days=days_ago),
            cost_estimate_paise=paise,
        ),
    )


async def test_the_days_budget_pauses_the_demo(api: Api, db: str) -> None:
    """Defaults: Rs 300 a day, and Rs 25 counted for a call whose cost is not known."""
    await api.new_cart()  # gives _spent the restaurant's id
    _, code = await _invite(api, calls_per_day=100)
    await _spent(db, 99_999, days_ago=2)  # another day's calls do not count
    await _spent(db, 25_000)
    assert (await _pass(api, code)).status_code == 201  # 250 + 25 reserved
    assert (await _pass(api, code)).status_code == 201  # 275 + 25
    resp = await _pass(api, code)
    assert (resp.status_code, _code(resp)) == (503, "DEMO_PAUSED")
    status = (await api.get("/demo/invites", "gateway")).json()
    assert (status["committed_paise_today"], status["daily_spend_paise"]) == (30_000, 30_000)


async def test_the_budget_is_never_passed_by_the_last_call(api: Api, db: str) -> None:
    await api.new_cart()
    _, code = await _invite(api)
    await _spent(db, 27_501)  # Rs 24.99 left: a call may cost Rs 25
    assert _code(await _pass(api, code)) == "DEMO_PAUSED"
    assert (await api.get("/demo/invites", "gateway")).json()["paused"] is True


async def test_deleting_calls_makes_no_room_for_more(api: Api, db: str) -> None:
    await api.new_cart()
    _, code = await _invite(api)
    for paise in (12_000, 12_000, None, 1_000):  # with Rs 25 for the unknown one: Rs 275
        await _spent(db, paise)
    past = dt.datetime.now(dt.UTC)
    await execute(db, update(calls).values(ended_at=past))
    for row in await fetch_all(db, select(calls.c.id)):
        assert (await api.delete(f"/calls/{row.id}", "voice")).status_code == 204
    assert await fetch_all(db, select(calls.c.id)) == []
    listed = (await api.get("/demo/invites", "gateway")).json()
    assert (listed["committed_paise_today"], listed["paused"]) == (27_500, False)
    assert (await _pass(api, code)).status_code == 201
    assert _code(await _pass(api, code)) == "DEMO_PAUSED"


async def test_a_used_pass_counts_until_its_call_is_in_the_log(api: Api, db: str) -> None:
    await api.new_cart()
    _, code = await _invite(api)
    await _spent(db, 27_500)
    token = (await _pass(api, code)).json()["token"]
    assert await _redeem(api, token) == 204
    assert _code(await _pass(api, code)) == "DEMO_PAUSED"


async def test_calls_still_going_on_count_towards_the_budget(api: Api, db: str) -> None:
    await api.new_cart()
    _, one = await _invite(api, calls_per_day=100)
    _, two = await _invite(api, calls_per_day=100)
    await _spent(db, 22_500)
    await _spent(db, None)  # a call without a cost yet: Rs 25, so Rs 50 are left
    answers = await asyncio.gather(*(_pass(api, code) for code in [one, two] * 6))
    assert Counter(r.status_code for r in answers) == {201: 2, 503: 10}


async def test_only_the_gateway_and_voice_reach_the_demo_routes(api: Api) -> None:
    assert (await api.post("/demo/invites", {"label": "x"}, "voice")).status_code == 403
    # The voice service buys the pass itself when a call comes by phone (P15).
    assert (await api.post("/demo/passes", {"code": "AAAA"}, "agent")).status_code == 403
    unknown = await api.post("/demo/passes", {"code": "AAAA"}, "voice")
    assert unknown.json()["error"]["code"] == "INVITE_INVALID"
    redeem = await api.post("/demo/passes/redeem", {"token": "x" * 40}, "gateway")
    assert redeem.status_code == 403
    assert (await api.get("/demo/invites", "agent")).status_code == 403


# ---------- delete my data ----------


async def _ordered_call(api: Api, phone: str) -> tuple[str, str]:
    """A call that ended with an order and a WhatsApp number."""
    call = await api.post("/calls", {"pipeline": "A", "channel": "takeaway"}, "voice")
    call_id: str = call.json()["call_id"]
    await api.post(f"/calls/{call_id}/consent", {}, "voice")
    await api.post(f"/calls/{call_id}/turns", {"role": "guest", "text": "naam Asha"}, "voice")
    cart = await api.new_cart()
    await api.add(cart["id"], "veg-biryani")
    contact = {"phone": phone, "whatsapp_consent": True}
    resp = await api.put(f"/carts/{cart['id']}/contact", contact, "voice")
    assert resp.status_code == 200, resp.text
    ready = (await api.confirm(cart["id"])).json()
    order = await api.place(cart["id"], ready["cart"]["version"], ready["confirmation_token"])
    assert order.status_code == 201, order.text
    end = {"outcome": "placed", "cart_id": cart["id"]}
    ended = await api.post(f"/calls/{call_id}/end", end, "voice")
    assert ended.status_code == 204, ended.text
    return call_id, order.json()["id"]


async def test_a_guest_can_have_their_data_deleted(api: Api, db: str) -> None:
    call_id, order_id = await _ordered_call(api, "9876543210")
    other_call, _ = await _ordered_call(api, "9876500000")
    await execute(db, update(orders).values(note="for Asha"))

    assert (await api.delete(f"/calls/{call_id}", "voice")).status_code == 204
    assert (await api.get(f"/calls/{call_id}", "gateway")).status_code == 404
    assert (await api.delete(f"/calls/{call_id}", "voice")).status_code == 404

    left = await fetch_all(db, select(transcript_turns.c.call_id))
    assert {str(r.call_id) for r in left} == {other_call}
    kept = {str(r.id): r for r in await fetch_all(db, select(orders))}
    assert (kept[order_id].phone_hash, kept[order_id].note) == (None, None)
    assert kept[order_id].total_paise > 0  # the sale itself stays in the books
    [contact] = await fetch_all(db, select(guest_contacts))  # the other guest's
    assert contact.phone_hash in {r.phone_hash for r in kept.values()}


async def test_a_number_stays_while_another_order_needs_it(api: Api, db: str) -> None:
    first, _ = await _ordered_call(api, "9876543210")
    second, _ = await _ordered_call(api, "9876543210")
    assert (await api.delete(f"/calls/{first}", "voice")).status_code == 204
    assert len(await fetch_all(db, select(guest_contacts))) == 1
    assert (await api.delete(f"/calls/{second}", "voice")).status_code == 204
    assert await fetch_all(db, select(guest_contacts)) == []


async def test_a_call_in_progress_is_not_deleted(api: Api, db: str) -> None:
    call = await api.post("/calls", {"pipeline": "A", "channel": "takeaway"}, "voice")
    path = f"/calls/{call.json()['call_id']}"
    resp = await api.delete(path, "voice")
    assert (resp.status_code, _code(resp)) == (409, "CALL_NOT_ENDED")
    for caller in ("gateway", "agent", "mcp"):
        assert (await api.delete(path, caller)).status_code == 403
    # one that crashed and never reported its end
    long_ago = dt.datetime.now(dt.UTC) - dt.timedelta(hours=2)
    await execute(db, update(calls).values(started_at=long_ago))
    assert (await api.delete(path, "voice")).status_code == 204


async def test_retention_also_forgets_phone_numbers_and_notes(api: Api, db: str) -> None:
    await _ordered_call(api, "9876543210")
    old = dt.datetime.now(dt.UTC) - dt.timedelta(days=31)
    for table in (carts, orders):
        await execute(db, update(table).values(updated_at=old, note="for Asha"))
    await _ordered_call(api, "9876500000")
    await execute(
        db,
        insert(guest_contacts).values(phone_hash="0" * 64, whatsapp_consent=False, updated_at=old),
    )
    assert (await api.post("/calls/retention", {}, "voice")).status_code == 200
    assert await fetch_all(db, select(orders).where(orders.c.note.is_not(None))) == []
    [with_phone] = await fetch_all(db, select(orders).where(orders.c.phone_hash.is_not(None)))
    [contact] = await fetch_all(db, select(guest_contacts))
    assert contact.phone_hash == with_phone.phone_hash
    [count] = await fetch_all(db, select(func.count()).select_from(orders))
    assert count[0] == 2
