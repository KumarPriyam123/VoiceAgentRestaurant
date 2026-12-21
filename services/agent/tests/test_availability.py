"""Staff 86 (marking an item unavailable) stops the agent offering it within one turn (P10)."""

import httpx2
import pytest
from agent_testkit import thread
from fastapi import FastAPI
from mcp.server import MCPServer

from orderbol_agent.llm import FakeLLM, FakeRequest, call, say
from orderbol_agent.runner import Agent
from orderbol_ordering.tools import InProcessMcp

pytestmark = pytest.mark.pg


async def test_marking_item_unavailable_stops_agent_offering_it_next_turn(
    agent: Agent,
    fake: FakeLLM,
    core_app: FastAPI,
    server: MCPServer,
    tokens: dict[str, str],
    items: dict[str, str],
) -> None:
    butter_id = items["butter-chicken"]
    seen_hits: list[bool] = []

    def inspect_search(request: FakeRequest) -> object:
        # Read the search_menu tool result returned to the model in this turn.
        tool_msgs = [
            m
            for m in request.messages
            if m.get("role") == "tool" and m.get("name") == "search_menu"
        ]
        assert tool_msgs
        payload = str(tool_msgs[-1]["content"])
        seen_hits.append("butter-chicken" in payload)
        return say("Checked the menu.")

    fake.add("router", say("order"))
    fake.add("order", call("search_menu", query="butter chicken"), inspect_search)
    tid = thread()

    # Turn 1: butter chicken is available -> search_menu returns it.
    await agent.run(tid, "butter chicken hai kya?", channel="takeaway")
    assert seen_hits == [True]

    # Staff marks butter chicken unavailable ("86") via the gateway caller token.
    async with httpx2.AsyncClient(
        base_url="http://core",
        headers={"Authorization": f"Bearer {tokens['gateway']}"},
        transport=httpx2.ASGITransport(app=core_app),
    ) as staff:
        resp = await staff.patch(f"/menu/items/{butter_id}/availability", json={"available": False})
        assert resp.status_code == 200, resp.text
        assert resp.json()["available"] is False

    # Turn 2 (very next turn!): butter chicken disappears from search_menu immediately.
    fake.add("router", say("order"))
    fake.add("order", call("search_menu", query="butter chicken"), inspect_search)
    await agent.run(tid, "butter chicken de do", channel="takeaway")
    assert seen_hits == [True, False]

    # A direct add_to_cart attempt via MCP is refused immediately with alternatives.
    async with InProcessMcp(server).session() as session:
        cart = await session.call("create_cart", {"channel": "takeaway"})
        assert cart.ok
        err = await session.call(
            "add_to_cart",
            {
                "cart_id": cart.data["id"],
                "item_id": butter_id,
                "qty": 1,
                "expected_version": cart.data["version"],
            },
        )
        assert not err.ok
        assert err.code == "ITEM_UNAVAILABLE"
        assert err.data["details"]["items"][0]["alternatives"]
