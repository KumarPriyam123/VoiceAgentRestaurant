"""Transactional outbox: an event row exists if and only if its transaction committed."""

import uuid

import pytest
from core_testkit import Api, fetch_all, fetch_outbox
from sqlalchemy import func, select

import orderbol_core.store.carts as carts_store
import orderbol_core.store.orders as orders_store
from orderbol_core.db import create_engine
from orderbol_core.schema import cart_lines, orders
from orderbol_core.store.outbox import emit


class BoomError(RuntimeError):
    pass


async def _emit_then(db: str, *, fail: bool) -> uuid.UUID:
    aggregate = uuid.uuid4()
    engine = create_engine(db)
    try:
        async with engine.begin() as conn:
            await emit(
                conn,
                aggregate_type="test",
                aggregate_id=aggregate,
                event_type="test.happened",
                payload={"id": aggregate},
            )
            if fail:
                raise BoomError
    except BoomError:
        pass
    finally:
        await engine.dispose()
    return aggregate


async def test_committed_transaction_keeps_its_event(db: str) -> None:
    aggregate = await _emit_then(db, fail=False)
    events = await fetch_outbox(db)
    assert [(e["aggregate_id"], e["payload"]) for e in events] == [
        (aggregate, {"id": str(aggregate)})
    ]


async def test_rolled_back_transaction_leaves_no_event(db: str) -> None:
    await _emit_then(db, fail=True)
    assert await fetch_outbox(db) == []


async def test_order_failing_after_its_event_rolls_back_order_and_event(
    api: Api, db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cart = await api.new_cart()
    await api.add(cart["id"], "kheer")
    rb = (await api.confirm(cart["id"])).json()
    before = await fetch_outbox(db)

    async def fail_after_insert(*_: object, **__: object) -> None:
        raise BoomError  # runs after the order, its lines and order.placed were written

    monkeypatch.setattr(orders_store, "get_order", fail_after_insert)
    with pytest.raises(BoomError):
        await api.place(cart["id"], rb["cart"]["version"], rb["confirmation_token"])

    assert await fetch_outbox(db) == before
    count = await fetch_all(db, select(func.count()).select_from(orders))
    assert count[0][0] == 0
    current = (await api.get(f"/carts/{cart['id']}")).json()
    assert (current["status"], current["version"]) == ("open", rb["cart"]["version"])


async def test_cart_change_failing_after_its_event_rolls_back(
    api: Api, db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cart = await api.new_cart()
    before = await fetch_outbox(db)
    real_get_cart = carts_store.get_cart

    async def fail(*_: object, **__: object) -> None:
        raise BoomError

    monkeypatch.setattr(carts_store, "get_cart", fail)
    with pytest.raises(BoomError):
        await api.add(cart["id"], "kheer")
    monkeypatch.setattr(carts_store, "get_cart", real_get_cart)

    assert await fetch_outbox(db) == before
    assert await fetch_all(db, select(cart_lines.c.id)) == []
    assert (await api.get(f"/carts/{cart['id']}")).json()["version"] == 1


async def test_refused_order_writes_nothing(api: Api, db: str) -> None:
    cart = await api.new_cart()
    await api.add(cart["id"], "kheer")
    rb = (await api.confirm(cart["id"])).json()
    before = await fetch_outbox(db)
    resp = await api.place(cart["id"], rb["cart"]["version"], "v1.k1.bad")
    assert resp.status_code == 409
    assert await fetch_outbox(db) == before
