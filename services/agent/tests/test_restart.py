"""Conversations survive the agent process: state is in Postgres, not in memory.

"Restart" here is a new ``Agent`` with a new checkpointer pool, a new MCP session
and a new model client, sharing nothing in memory with the first one. A real
SIGKILL of a uvicorn process is not exercised (see docs/HANDOFF.md).
"""

import traceback
from typing import Any

import pytest
from agent_testkit import CHECKPOINT_SCHEMA, MODELS, kinds, thread
from mcp.server import MCPServer

from orderbol_agent.checkpoint import open_checkpointer
from orderbol_agent.llm import FakeLLM, FakeRequest, LLMResponse, call, say
from orderbol_agent.runner import Agent
from orderbol_agent.tools import InProcessMcp

pytestmark = pytest.mark.pg


async def test_thread_resumes_with_the_same_cart_after_a_restart(
    db: str, server: MCPServer, items: dict[str, str]
) -> None:
    tid = thread()
    async with open_checkpointer(db, CHECKPOINT_SCHEMA) as saver:
        fake = FakeLLM()
        first = Agent(checkpointer=saver, llm=fake, models=MODELS, mcp=InProcessMcp(server))
        fake.add("router", say("order"))
        fake.add(
            "order",
            call("add_to_cart", item_id=items["paneer-tikka"], qty=1),
            say("One paneer tikka added."),
        )
        ordered = await first.run(tid, "ek paneer tikka", channel="dine_in", table_number=7)
        readback = await first.run(tid, "that's all")
        assert readback["stage"] == "confirming"
    del first, saver, fake  # the first process is gone

    async with open_checkpointer(db, CHECKPOINT_SCHEMA) as saver:
        second = Agent(checkpointer=saver, llm=FakeLLM(), models=MODELS, mcp=InProcessMcp(server))
        state = await second.state(tid)
        assert state["cart_id"] == ordered["cart"]["id"]
        assert state["stage"] == "confirming"
        assert state["table_number"] == 7
        placed = await second.run(tid, "yes")
        assert placed["stage"] == "placed"
        assert placed["order"]["total_paise"] == readback["cart"]["total_paise"]


def _crash(request: FakeRequest) -> LLMResponse:
    raise RuntimeError("process killed mid-turn")


async def test_crash_mid_turn_resumes_from_the_cart_core_has(
    db: str, server: MCPServer, items: dict[str, str]
) -> None:
    tid = thread()
    async with open_checkpointer(db, CHECKPOINT_SCHEMA) as saver:
        fake = FakeLLM()
        first = Agent(checkpointer=saver, llm=fake, models=MODELS, mcp=InProcessMcp(server))
        fake.add("router", say("order"), say("order"))
        fake.add(
            "order",
            call("add_to_cart", item_id=items["dal-tadka"], qty=1),
            say("Dal tadka added."),
            # Second turn: the add reaches core, then the process dies before the turn ends.
            call("add_to_cart", item_id=items["jeera-rice"], qty=2),
            _crash,
        )
        await first.run(tid, "one dal tadka")
        with pytest.raises(ExceptionGroup) as crashed:  # raised inside the MCP session's task group
            await first.run(tid, "and two jeera rice")
        assert "process killed" in "".join(traceback.format_exception(crashed.value))

    async with open_checkpointer(db, CHECKPOINT_SCHEMA) as saver:
        second = Agent(checkpointer=saver, llm=FakeLLM(), models=MODELS, mcp=InProcessMcp(server))
        resumed: dict[str, Any] = await second.run(tid, "that's all")
        # The read-back is of the cart as core has it, including the add that landed
        # before the crash; the guest hears it before anything is placed.
        assert resumed["stage"] == "confirming"
        assert len(kinds(resumed["events"], "readback")) == 1
        names = {(line["name_en"], line["qty"]) for line in resumed["cart"]["lines"]}
        assert names == {("Dal Tadka", 1), ("Jeera Rice", 2)}
        assert "Jeera Rice" in resumed["reply"]


async def test_a_cart_core_no_longer_has_is_dropped(agent: Agent) -> None:
    """A thread can outlive its cart (database restored, cart purged): start a new one."""
    tid = thread()
    config: Any = {"configurable": {"thread_id": tid}}
    await agent.graph.aupdate_state(
        config, {"cart_id": "00000000-0000-4000-8000-000000000000", "cart_version": 3}
    )
    result = await agent.run(tid, "that's all")
    assert result["cart"] is None
    assert result["stage"] == "ordering"
    assert "empty" in result["reply"]
