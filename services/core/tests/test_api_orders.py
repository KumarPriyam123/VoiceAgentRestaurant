"""Order API: read-back gate, idempotency, token rules, price snapshot, lifecycle."""

import re
from typing import Any

import pytest
from core_testkit import Api, FakeClock, execute, fetch_all, fetch_outbox
from sqlalchemy import select, update

from orderbol_core.schema import menu_items, orders

TTL = 300


def _error(resp: Any) -> tuple[str, dict[str, Any]]:
    err = resp.json()["error"]
    return err["code"], err["details"]


async def _ready_cart(api: Api, channel: str = "takeaway") -> tuple[str, dict[str, Any]]:
    cart = await api.new_cart(channel, table=4 if channel == "dine_in" else None)
    await api.add(cart["id"], "chicken-biryani", 1, {"addons": "raita"})
    await api.add(cart["id"], "masala-chai", 2)
    resp = await api.confirm(cart["id"])
    assert resp.status_code == 200, resp.text
    readback: dict[str, Any] = resp.json()
    return cart["id"], readback


async def test_place_order_after_readback(api: Api, db: str) -> None:
    cart_id, readback = await _ready_cart(api, "dine_in")
    assert readback["text_en"].startswith("Your order: 1 Chicken Biryani (Raita); 2 Masala Chai.")
    assert "आपका ऑर्डर: 1 चिकन बिरयानी (रायता); 2 मसाला चाय" in readback["text_hi"]
    assert "Aapka order: 1 Chicken Biryani (Raita); 2 Masala Chai." in readback["text_hinglish"]
    resp = await api.place(cart_id, readback["cart"]["version"], readback["confirmation_token"])
    assert resp.status_code == 201, resp.text
    order = resp.json()
    assert re.fullmatch(r"CC-\d{6}-001", order["number"])
    assert order["table_number"] == 4
    assert order["totals"] == readback["cart"]["totals"]
    assert [(line["name_en"], line["qty"]) for line in order["lines"]] == [
        ("Chicken Biryani", 1),
        ("Masala Chai", 2),
    ]
    assert order["lines"][0]["options"][0]["slug"] == "raita"
    assert order["version"] == 1

    cart = (await api.get(f"/carts/{cart_id}")).json()
    assert cart["status"] == "ordered"
    events = [e["event_type"] for e in await fetch_outbox(db)]
    assert events[-1] == "order.placed"
    assert "cart.readback_issued" in events

    business_date = (
        await fetch_all(db, select(orders.c.business_date).where(orders.c.id == order["id"]))
    )[0][0]
    assert order["number"] == f"CC-{business_date:%y%m%d}-001"


async def test_daily_sequence_increments(api: Api) -> None:
    numbers = []
    for _ in range(2):
        cart_id, rb = await _ready_cart(api)
        resp = await api.place(cart_id, rb["cart"]["version"], rb["confirmation_token"])
        numbers.append(resp.json()["number"])
    assert [n[-3:] for n in numbers] == ["001", "002"]


async def test_same_key_replays_the_same_order(api: Api, db: str) -> None:
    cart_id, rb = await _ready_cart(api)
    args = (cart_id, rb["cart"]["version"], rb["confirmation_token"], "key-0000001")
    first = await api.place(*args)
    again = await api.place(*args)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json() == first.json()
    assert len(await fetch_all(db, select(orders.c.id))) == 1


async def test_same_key_on_another_cart_is_refused(api: Api) -> None:
    cart_a, rb_a = await _ready_cart(api)
    cart_b, rb_b = await _ready_cart(api)
    await api.place(cart_a, rb_a["cart"]["version"], rb_a["confirmation_token"], "shared-key-1")
    resp = await api.place(
        cart_b, rb_b["cart"]["version"], rb_b["confirmation_token"], "shared-key-1"
    )
    assert resp.status_code == 409
    assert _error(resp)[0] == "IDEMPOTENCY_KEY_REUSED"


async def test_ordered_cart_is_closed(api: Api) -> None:
    cart_id, rb = await _ready_cart(api)
    await api.place(cart_id, rb["cart"]["version"], rb["confirmation_token"])
    again = await api.place(cart_id, rb["cart"]["version"], rb["confirmation_token"])
    assert again.status_code == 409
    assert _error(again)[0] == "CART_NOT_OPEN"
    add = await api.add(cart_id, "kheer")
    assert add.status_code == 409
    assert _error(add)[0] == "CART_NOT_OPEN"


# ---------- confirmation token (DoD) ----------


async def _mutate(api: Api, cart_id: str, how: str) -> None:
    cart = (await api.get(f"/carts/{cart_id}")).json()
    line_id = cart["lines"][0]["id"]
    if how == "add":
        resp = await api.add(cart_id, "kheer")
    elif how == "qty":
        resp = await api.patch(f"/carts/{cart_id}/lines/{line_id}", {"qty": 2})
    elif how == "remove":
        resp = await api.delete(f"/carts/{cart_id}/lines/{line_id}")
    else:
        resp = await api.put(f"/carts/{cart_id}/note", {"note": "no onion"})
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("how", ["add", "qty", "remove", "note"])
async def test_token_rejected_after_any_cart_change(api: Api, how: str) -> None:
    cart_id, rb = await _ready_cart(api)
    token, version = rb["confirmation_token"], rb["cart"]["version"]
    await _mutate(api, cart_id, how)

    stale = await api.place(cart_id, version, token)
    assert stale.status_code == 409
    assert _error(stale)[0] == "VERSION_CONFLICT"
    # Claiming the new version does not help: the token is bound to the old one.
    current = (await api.get(f"/carts/{cart_id}")).json()["version"]
    forged = await api.place(cart_id, current, token)
    assert forged.status_code == 409
    assert _error(forged) == ("INVALID_TOKEN", {"reason": "stale_version"})


@pytest.mark.parametrize(("wait", "status"), [(TTL - 1, 201), (TTL, 409), (TTL + 60, 409)])
async def test_token_expires_after_ttl(api: Api, clock: FakeClock, wait: int, status: int) -> None:
    cart_id, rb = await _ready_cart(api)
    clock.advance(wait)
    resp = await api.place(cart_id, rb["cart"]["version"], rb["confirmation_token"])
    assert resp.status_code == status
    if status == 409:
        assert _error(resp) == ("INVALID_TOKEN", {"reason": "expired"})


async def test_token_of_another_cart_is_refused(api: Api) -> None:
    _, rb_a = await _ready_cart(api)
    cart_b, rb_b = await _ready_cart(api)
    assert rb_a["cart"]["version"] == rb_b["cart"]["version"]
    resp = await api.place(cart_b, rb_b["cart"]["version"], rb_a["confirmation_token"])
    assert _error(resp) == ("INVALID_TOKEN", {"reason": "wrong_cart"})


async def test_tampered_token_is_refused(api: Api) -> None:
    cart_id, rb = await _ready_cart(api)
    parts = rb["confirmation_token"].split(".")
    parts[4] = "1"  # claim a total of one paisa
    resp = await api.place(cart_id, rb["cart"]["version"], ".".join(parts))
    assert _error(resp) == ("INVALID_TOKEN", {"reason": "bad_signature"})


async def test_price_change_after_readback_is_refused(api: Api, db: str) -> None:
    cart_id, rb = await _ready_cart(api)
    await execute(
        db,
        update(menu_items).where(menu_items.c.slug == "masala-chai").values(price_paise=6000),
    )
    resp = await api.place(cart_id, rb["cart"]["version"], rb["confirmation_token"])
    code, details = _error(resp)
    assert (resp.status_code, code) == (409, "PRICE_CHANGED")
    assert details["confirmed_total_paise"] == rb["cart"]["totals"]["total_paise"]
    assert details["current_total_paise"] > details["confirmed_total_paise"]


async def test_item_sold_out_after_readback_is_listed(api: Api) -> None:
    cart_id, rb = await _ready_cart(api)
    chai = await api.item("masala-chai")
    await api.patch(
        f"/menu/items/{chai['id']}/availability", {"available": False}, caller="gateway"
    )
    resp = await api.place(cart_id, rb["cart"]["version"], rb["confirmation_token"])
    code, details = _error(resp)
    assert (resp.status_code, code) == (409, "ITEM_UNAVAILABLE")
    assert [i["name_en"] for i in details["items"]] == ["Masala Chai"]
    # The read-back is refused too until the guest changes the cart.
    again = await api.confirm(cart_id)
    assert again.status_code == 409
    assert _error(again)[0] == "ITEM_UNAVAILABLE"


async def test_empty_cart_cannot_be_read_back(api: Api) -> None:
    cart = await api.new_cart()
    resp = await api.confirm(cart["id"])
    assert resp.status_code == 409
    assert _error(resp)[0] == "EMPTY_CART"


async def test_order_keeps_its_price_snapshot(api: Api, db: str) -> None:
    cart_id, rb = await _ready_cart(api)
    order = (await api.place(cart_id, rb["cart"]["version"], rb["confirmation_token"])).json()
    await execute(db, update(menu_items).values(price_paise=1))
    again = (await api.get(f"/orders/{order['id']}")).json()
    assert again["totals"] == order["totals"]
    assert again["lines"] == order["lines"]


# ---------- lifecycle ----------


async def _placed(api: Api) -> dict[str, Any]:
    cart_id, rb = await _ready_cart(api)
    resp = await api.place(cart_id, rb["cart"]["version"], rb["confirmation_token"])
    order: dict[str, Any] = resp.json()
    return order


async def _move(api: Api, order_id: str, to: str, version: int) -> Any:
    body = {"to": to, "expected_version": version}
    return await api.post(f"/orders/{order_id}/transitions", body, caller="gateway")


async def test_order_walks_through_its_lifecycle(api: Api, db: str) -> None:
    order = await _placed(api)
    version = order["version"]
    for status in ("accepted", "preparing", "ready", "completed"):
        resp = await _move(api, order["id"], status, version)
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == status
        version = resp.json()["version"]
    assert version == 5
    changes = [
        e["payload"] for e in await fetch_outbox(db) if e["event_type"] == "order.status_changed"
    ]
    assert [(c["from"], c["to"]) for c in changes] == [
        ("placed", "accepted"),
        ("accepted", "preparing"),
        ("preparing", "ready"),
        ("ready", "completed"),
    ]


async def test_stale_transition_returns_409(api: Api) -> None:
    order = await _placed(api)
    assert (await _move(api, order["id"], "accepted", 1)).status_code == 200
    stale = await _move(api, order["id"], "cancelled", 1)
    code, details = _error(stale)
    assert (stale.status_code, code) == (409, "VERSION_CONFLICT")
    assert details["current_version"] == 2
    assert details["current_status"] == "accepted"
    current = (await api.get(f"/orders/{order['id']}")).json()
    assert current["status"] == "accepted"


async def test_transition_not_in_table_returns_409(api: Api) -> None:
    order = await _placed(api)
    resp = await _move(api, order["id"], "ready", 1)
    code, details = _error(resp)
    assert (resp.status_code, code) == (409, "INVALID_TRANSITION")
    assert details["allowed"] == ["accepted", "cancelled"]


async def test_only_staff_move_orders(api: Api) -> None:
    order = await _placed(api)
    body = {"to": "accepted", "expected_version": 1}
    for caller in ("mcp", "agent", "voice"):
        resp = await api.post(f"/orders/{order['id']}/transitions", body, caller=caller)
        assert resp.status_code == 403
