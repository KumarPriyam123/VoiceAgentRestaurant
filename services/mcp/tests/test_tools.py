"""Every tool and resource through a real MCP client, against core on real Postgres.

The read-back gate (I3, I4): ``place_order`` fails without a token, with a token
that is not core's, with a stale token after a cart change, and after expiry.
"""

import json
from typing import Any

import httpx2
from core_testkit import FakeClock
from mcp import Client
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextResourceContents

from orderbol_mcp.server import ALLERGEN_POLICY_URI, MENU_URI

TTL_SECONDS = 300  # core's default CONFIRM_TOKEN_TTL_SECONDS


class Calls:
    """Wraps the client and remembers which tools were called."""

    def __init__(self, client: Client) -> None:
        self.client = client
        self.called: set[str] = set()

    async def raw(self, name: str, args: dict[str, Any]) -> CallToolResult:
        self.called.add(name)
        return await self.client.call_tool(name, args)

    async def ok(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await self.raw(name, args)
        assert not result.is_error, result.content
        assert result.structured_content is not None
        # The text the model reads carries the same data as structured_content.
        assert json.loads(result.content[0].text) == result.structured_content  # type: ignore[union-attr]
        return result.structured_content

    async def err(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await self.raw(name, args)
        assert result.is_error, result.structured_content
        assert result.structured_content is None
        body: dict[str, Any] = json.loads(result.content[0].text)["error"]  # type: ignore[union-attr]
        assert body["next_step"]
        return body


async def _find(calls: Calls, text: str) -> str:
    resolved = await calls.ok("resolve_dish", {"text": text})
    assert resolved["status"] == "matched", resolved
    item_id: str = resolved["candidates"][0]["item_id"]
    return item_id


async def _cart_with(calls: Calls, *dishes: str) -> dict[str, Any]:
    cart = await calls.ok("create_cart", {"channel": "takeaway"})
    for dish in dishes:
        cart = await calls.ok(
            "add_to_cart",
            {
                "cart_id": cart["id"],
                "item_id": await _find(calls, dish),
                "expected_version": cart["version"],
            },
        )
    return cart


async def test_every_tool_and_resource_in_one_order(server: MCPServer) -> None:
    async with Client(server, raise_exceptions=True) as client:
        calls = Calls(client)

        found = await calls.ok("search_menu", {"query": "kuch bina pyaaz lehsun ka", "limit": 5})
        assert found["hits"]
        assert all(h["is_jain"] for h in found["hits"])
        allergy = await calls.ok("search_menu", {"query": "dessert", "exclude_allergens": ["nuts"]})
        assert allergy["notices"], "an allergen filter must carry the caveat (I5)"
        assert all("nuts" not in h["allergens_listed"] for h in allergy["hits"])

        chicken = await _find(calls, "butter chicken")
        item = await calls.ok("get_item", {"item_id": chicken})
        spice = next(g for g in item["option_groups"] if g["key"] == "spice")
        hot = next(o for o in spice["options"] if o["slug"] == "hot")

        cart = await calls.ok("create_cart", {"channel": "dine_in", "table_number": 5})
        assert (cart["version"], cart["lines"]) == (1, [])
        cart = await calls.ok(
            "add_to_cart",
            {
                "cart_id": cart["id"],
                "item_id": chicken,
                "qty": 2,
                "option_ids": [hot["id"]],
                "expected_version": cart["version"],
            },
        )
        naan = await _find(calls, "butter naan")
        cart = await calls.ok(
            "add_to_cart",
            {"cart_id": cart["id"], "item_id": naan, "qty": 3, "expected_version": cart["version"]},
        )
        naan_line = next(line for line in cart["lines"] if line["item_id"] == naan)
        cart = await calls.ok(
            "update_cart_line",
            {
                "cart_id": cart["id"],
                "line_id": naan_line["id"],
                "qty": 2,
                "expected_version": cart["version"],
            },
        )
        assert next(line for line in cart["lines"] if line["item_id"] == naan)["qty"] == 2
        lassi = await _find(calls, "sweet lassi")
        cart = await calls.ok(
            "add_to_cart",
            {"cart_id": cart["id"], "item_id": lassi, "expected_version": cart["version"]},
        )
        lassi_line = next(line for line in cart["lines"] if line["item_id"] == lassi)
        cart = await calls.ok(
            "remove_from_cart",
            {
                "cart_id": cart["id"],
                "line_id": lassi_line["id"],
                "expected_version": cart["version"],
            },
        )
        viewed = await calls.ok("view_cart", {"cart_id": cart["id"]})
        assert viewed == cart
        assert len(cart["lines"]) == 2

        readback = await calls.ok(
            "request_confirmation", {"cart_id": cart["id"], "expected_version": cart["version"]}
        )
        assert readback["cart"]["totals"] == cart["totals"]
        assert readback["text_en"]
        assert readback["text_hi"]
        assert readback["text_hinglish"]
        assert readback["confirmation_token"]

        order = await calls.ok(
            "place_order",
            {
                "cart_id": cart["id"],
                "cart_version": readback["cart"]["version"],
                "confirmation_token": readback["confirmation_token"],
                "idempotency_key": "test-order-0001",
            },
        )
        assert order["totals"] == cart["totals"]  # the engine's total, unchanged by the MCP layer
        status = await calls.ok("order_status", {"order_id": order["id"]})
        assert (status["number"], status["status"]) == (order["number"], "placed")

        staff = await calls.ok(
            "request_staff", {"reason": "guest_asked", "channel": "dine_in", "table_number": 5}
        )
        assert staff["status"] == "open"

        contact = await calls.ok(
            "save_whatsapp_contact",
            {"phone": "9876543210", "whatsapp_consent": True, "order_id": order["id"]},
        )
        assert contact["whatsapp_consent"] is True
        assert contact["masked_phone"] == "**********10"

        listed = {t.name for t in (await client.list_tools()).tools}
        assert calls.called == listed

        read: set[str] = set()
        for resource in (await client.list_resources()).resources:
            contents = (await client.read_resource(str(resource.uri))).contents
            assert isinstance(contents[0], TextResourceContents)
            assert contents[0].text
            read.add(str(resource.uri))
        assert read == {MENU_URI, ALLERGEN_POLICY_URI}

        menu = json.loads(
            (await client.read_resource(MENU_URI)).contents[0].text  # type: ignore[union-attr]
        )
        assert {i["id"] for c in menu["categories"] for i in c["items"]} >= {chicken, naan, lassi}
        policy = (await client.read_resource(ALLERGEN_POLICY_URI)).contents[0].text  # type: ignore[union-attr]
        assert "Never say a dish is safe" in policy


async def test_place_order_without_a_token_is_refused(server: MCPServer) -> None:
    async with Client(server, raise_exceptions=True) as client:
        calls = Calls(client)
        cart = await _cart_with(calls, "butter naan")
        base = {
            "cart_id": cart["id"],
            "cart_version": cart["version"],
            "idempotency_key": "no-token-01",
        }

        missing = await calls.raw("place_order", base)  # the schema requires a token
        assert missing.is_error
        empty = await calls.raw("place_order", {**base, "confirmation_token": ""})
        assert empty.is_error
        made_up = await calls.err(
            "place_order", {**base, "confirmation_token": "yes-the-guest-agreed"}
        )
        assert made_up["code"] == "INVALID_TOKEN"

        # Nothing was ordered: the cart is still open and can be confirmed properly.
        assert (await calls.ok("view_cart", {"cart_id": cart["id"]}))["status"] == "open"


async def test_place_order_with_a_stale_token_after_a_cart_change_is_refused(
    server: MCPServer,
) -> None:
    async with Client(server, raise_exceptions=True) as client:
        calls = Calls(client)
        cart = await _cart_with(calls, "butter naan")
        readback = await calls.ok(
            "request_confirmation", {"cart_id": cart["id"], "expected_version": cart["version"]}
        )
        # The guest adds something after hearing the read-back.
        changed = await calls.ok(
            "add_to_cart",
            {
                "cart_id": cart["id"],
                "item_id": await _find(calls, "masala chai"),
                "expected_version": cart["version"],
            },
        )
        old_token = readback["confirmation_token"]

        stale = await calls.err(
            "place_order",
            {
                "cart_id": cart["id"],
                "cart_version": readback["cart"]["version"],
                "confirmation_token": old_token,
                "idempotency_key": "stale-0001",
            },
        )
        assert stale["code"] == "VERSION_CONFLICT"
        assert stale["cart"]["version"] == changed["version"]  # the host gets the current cart
        assert "request_confirmation" in stale["next_step"]

        # Claiming the new version with the old token does not work either.
        forged = await calls.err(
            "place_order",
            {
                "cart_id": cart["id"],
                "cart_version": changed["version"],
                "confirmation_token": old_token,
                "idempotency_key": "stale-0002",
            },
        )
        assert forged["code"] == "INVALID_TOKEN"

        fresh = await calls.ok(
            "request_confirmation", {"cart_id": cart["id"], "expected_version": changed["version"]}
        )
        order = await calls.ok(
            "place_order",
            {
                "cart_id": cart["id"],
                "cart_version": fresh["cart"]["version"],
                "confirmation_token": fresh["confirmation_token"],
                "idempotency_key": "stale-0003",
            },
        )
        assert len(order["lines"]) == 2


async def test_place_order_with_an_expired_token_is_refused(
    server: MCPServer, clock: FakeClock
) -> None:
    async with Client(server, raise_exceptions=True) as client:
        calls = Calls(client)
        cart = await _cart_with(calls, "butter naan")
        readback = await calls.ok(
            "request_confirmation", {"cart_id": cart["id"], "expected_version": cart["version"]}
        )
        clock.advance(TTL_SECONDS + 1)
        expired = await calls.err(
            "place_order",
            {
                "cart_id": cart["id"],
                "cart_version": readback["cart"]["version"],
                "confirmation_token": readback["confirmation_token"],
                "idempotency_key": "expired-01",
            },
        )
        assert expired["code"] == "INVALID_TOKEN"


async def test_same_idempotency_key_returns_the_same_order(server: MCPServer) -> None:
    async with Client(server, raise_exceptions=True) as client:
        calls = Calls(client)
        cart = await _cart_with(calls, "butter naan")
        readback = await calls.ok(
            "request_confirmation", {"cart_id": cart["id"], "expected_version": cart["version"]}
        )
        args = {
            "cart_id": cart["id"],
            "cart_version": readback["cart"]["version"],
            "confirmation_token": readback["confirmation_token"],
            "idempotency_key": "replay-0001",
        }
        first = await calls.ok("place_order", args)
        again = await calls.ok("place_order", args)
        assert again["id"] == first["id"]


async def test_stale_expected_version_returns_the_current_cart(server: MCPServer) -> None:
    async with Client(server, raise_exceptions=True) as client:
        calls = Calls(client)
        cart = await _cart_with(calls, "butter naan")
        naan = cart["lines"][0]["item_id"]
        newer = await calls.ok(
            "add_to_cart",
            {"cart_id": cart["id"], "item_id": naan, "expected_version": cart["version"]},
        )
        conflict = await calls.err(
            "add_to_cart",
            {"cart_id": cart["id"], "item_id": naan, "expected_version": cart["version"]},
        )
        assert conflict["code"] == "VERSION_CONFLICT"
        assert conflict["details"]["current_version"] == newer["version"]
        assert conflict["cart"] == newer


async def test_sold_out_dish_comes_back_with_alternatives(
    server: MCPServer, staff: httpx2.AsyncClient
) -> None:
    async with Client(server, raise_exceptions=True) as client:
        calls = Calls(client)
        dal = await _find(calls, "dal makhani")
        resp = await staff.patch(f"/menu/items/{dal}/availability", json={"available": False})
        assert resp.status_code == 200
        cart = await calls.ok("create_cart", {"channel": "takeaway"})
        sold_out = await calls.err(
            "add_to_cart",
            {"cart_id": cart["id"], "item_id": dal, "expected_version": cart["version"]},
        )
        assert sold_out["code"] == "ITEM_UNAVAILABLE"
        [entry] = sold_out["details"]["items"]
        assert entry["item_id"] == dal
        assert entry["alternatives"]
        assert dal not in {a["item_id"] for a in entry["alternatives"]}
        # Search never offers the sold-out dish.
        found = await calls.ok("search_menu", {"query": "dal makhani"})
        assert dal not in {h["item_id"] for h in found["hits"]}


async def test_bad_arguments_are_tool_errors_the_model_can_read(server: MCPServer) -> None:
    async with Client(server, raise_exceptions=True) as client:
        calls = Calls(client)
        result = await calls.raw("add_to_cart", {"cart_id": "not-a-uuid", "item_id": "x"})
        assert result.is_error
        unknown = await calls.err("view_cart", {"cart_id": "00000000-0000-4000-8000-000000000000"})
        assert unknown["code"] == "CART_NOT_FOUND"


async def test_an_unlisted_tool_name_does_nothing(server: MCPServer) -> None:
    # The SDK answers an unknown tool with an error result; no other path to core exists.
    async with Client(server, raise_exceptions=True) as client:
        result = await client.call_tool("place_order_now", {"cart_id": "x"})
        assert result.is_error
        assert "place_order_now" in result.content[0].text  # type: ignore[union-attr]
