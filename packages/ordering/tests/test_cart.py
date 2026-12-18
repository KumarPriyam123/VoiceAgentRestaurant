"""The cart session and read-back helpers both voice pipelines order through."""

from __future__ import annotations

from collections import deque
from typing import Any

from orderbol_ordering.cart import CartSession, place_arguments, request_readback
from orderbol_ordering.tools import ToolResult

CART = {"id": "c1", "version": 1, "lines": [], "totals": {"total_paise": 0}}


class Script:
    """Answers tool calls in order and remembers them."""

    def __init__(self, *results: ToolResult) -> None:
        self.results = deque(results)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, name: str, args: dict[str, Any]) -> ToolResult:
        self.calls.append((name, args))
        return self.results.popleft()


async def test_the_first_dish_opens_the_cart_and_code_fills_in_its_own_arguments() -> None:
    call = Script(ToolResult(True, CART), ToolResult(True, {**CART, "version": 2}))
    cart = CartSession(channel="dine_in", table_number=3)
    made_up = {"item_id": "i1", "qty": 1, "cart_id": "someone-else", "expected_version": 99}
    result = await cart.run("add_to_cart", made_up, call=call)
    assert result.ok
    assert call.calls == [
        ("create_cart", {"channel": "dine_in", "table_number": 3}),
        ("add_to_cart", {"item_id": "i1", "qty": 1, "cart_id": "c1", "expected_version": 1}),
    ]
    assert (cart.cart_id, cart.version, cart.changed) == ("c1", 2, True)


async def test_changing_a_cart_that_does_not_exist_calls_nothing() -> None:
    call = Script()
    result = await CartSession(channel="takeaway").run("remove_from_cart", {}, call=call)
    assert result.code == "EMPTY_CART"
    assert call.calls == []


async def test_a_refused_change_brings_the_cart_up_to_date() -> None:
    stale = ToolResult(False, {"code": "VERSION_CONFLICT", "cart": {**CART, "version": 5}})
    cart = CartSession(channel="takeaway", cart_id="c1", version=1, cart=CART)
    await cart.run("update_cart_line", {"line_id": "l1", "qty": 2}, call=Script(stale))
    assert cart.version == 5


async def test_the_readback_follows_a_cart_that_changed_meanwhile() -> None:
    fresh = {**CART, "version": 4}
    call = Script(
        ToolResult(False, {"code": "VERSION_CONFLICT", "cart": fresh}),
        ToolResult(True, {"confirmation_token": "t", "cart": fresh}),
    )
    asked = await request_readback("c1", 1, call=call)
    assert asked.result.ok
    assert asked.fresh_cart == fresh
    assert [args["expected_version"] for _, args in call.calls] == [1, 4]


def test_the_idempotency_key_depends_only_on_the_conversation_and_the_readback() -> None:
    first = place_arguments("call:1", "c1", 2, "token")
    other_token = place_arguments("call:1", "c1", 2, "new")
    other_call = place_arguments("call:2", "c1", 2, "token")
    assert first == place_arguments("call:1", "c1", 2, "token")
    assert len({a["idempotency_key"] for a in (first, other_token, other_call)}) == 3
