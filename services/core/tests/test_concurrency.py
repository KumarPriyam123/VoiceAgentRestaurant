"""Concurrency against real Postgres: parallel requests through the full API stack.

Requests run as concurrent asyncio tasks over the app's connection pool, so
several transactions really are open in Postgres at the same time and contend
for the same cart row.
"""

import asyncio
from collections import Counter
from typing import Any

from core_testkit import Api, fetch_all, fetch_outbox
from sqlalchemy import func, select

from orderbol_core.schema import orders

PARALLEL = 20


async def _ready_cart(api: Api) -> tuple[str, int, str]:
    cart = await api.new_cart()
    await api.add(cart["id"], "veg-biryani", 2)
    rb = (await api.confirm(cart["id"])).json()
    return cart["id"], rb["cart"]["version"], rb["confirmation_token"]


async def _order_count(db: str) -> int:
    rows = await fetch_all(db, select(func.count()).select_from(orders))
    count: int = rows[0][0]
    return count


async def test_parallel_same_key_creates_one_order(api: Api, db: str) -> None:
    cart_id, version, token = await _ready_cart(api)
    results = await asyncio.gather(
        *(api.place(cart_id, version, token, "same-key-0001") for _ in range(PARALLEL))
    )
    statuses = Counter(r.status_code for r in results)
    assert statuses == {201: 1, 200: PARALLEL - 1}, statuses
    assert len({r.json()["id"] for r in results}) == 1
    assert await _order_count(db) == 1
    placed = [e for e in await fetch_outbox(db) if e["event_type"] == "order.placed"]
    assert len(placed) == 1


async def test_parallel_different_keys_on_one_version_create_one_order(api: Api, db: str) -> None:
    cart_id, version, token = await _ready_cart(api)
    results = await asyncio.gather(
        *(api.place(cart_id, version, token, f"key-{i:08d}") for i in range(PARALLEL))
    )
    statuses = Counter(r.status_code for r in results)
    assert statuses == {201: 1, 409: PARALLEL - 1}, statuses
    codes = {r.json()["error"]["code"] for r in results if r.status_code == 409}
    assert codes <= {"CART_NOT_OPEN", "VERSION_CONFLICT"}
    assert await _order_count(db) == 1


async def test_parallel_same_key_on_two_carts_creates_one_order(api: Api, db: str) -> None:
    carts = [await _ready_cart(api) for _ in range(2)]
    results = await asyncio.gather(
        *(api.place(c, v, t, "contested-key") for c, v, t in carts for _ in range(5))
    )
    created = [r for r in results if r.status_code == 201]
    assert len(created) == 1
    winner = created[0].json()["cart_id"]
    for r in results:
        body: dict[str, Any] = r.json()
        if r.status_code == 200:
            assert body["cart_id"] == winner
        elif r.status_code == 409:
            assert body["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert await _order_count(db) == 1


async def test_parallel_adds_never_lose_an_update(api: Api) -> None:
    cart = await api.new_cart()
    results = await asyncio.gather(*(api.add(cart["id"], "tandoori-roti") for _ in range(PARALLEL)))
    assert all(r.status_code == 200 for r in results)
    final = (await api.get(f"/carts/{cart['id']}")).json()
    assert final["version"] == 1 + PARALLEL
    assert final["lines"][0]["qty"] == PARALLEL
    assert sorted(r.json()["version"] for r in results) == list(range(2, PARALLEL + 2))
