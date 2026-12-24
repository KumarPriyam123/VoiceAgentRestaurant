"""Conversations survive the agent process: state is in Postgres, not in memory.

Most tests "restart" with a new ``Agent``: a new checkpointer pool, MCP session and
model client, sharing nothing in memory with the first one. One test kills a real
child process (TerminateProcess on Windows, SIGKILL elsewhere) in the middle of a
turn and resumes the thread from a fresh stack.
"""

import asyncio
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Any

import pytest
from agent_testkit import CHECKPOINT_SCHEMA, MODELS, kinds, stack, thread
from mcp.server import MCPServer
from psycopg_pool import AsyncConnectionPool

from orderbol_agent.checkpoint import forget_older_than, open_checkpointer
from orderbol_agent.llm import FakeLLM, FakeRequest, LLMResponse, call, say
from orderbol_agent.runner import Agent
from orderbol_ordering.tools import InProcessMcp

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


def test_thread_resumes_after_the_process_is_killed_mid_turn(
    core_dsn: str, items: dict[str, str], tmp_path: Path
) -> None:
    tid = thread()
    errors = (tmp_path / "child.err").open("w", encoding="utf-8")
    child = subprocess.Popen(  # the test's own interpreter and script
        [
            sys.executable,
            str(Path(__file__).with_name("agent_child.py")),
            core_dsn,
            tid,
            items["paneer-tikka"],
            items["sweet-lassi"],
        ],
        stdout=subprocess.PIPE,  # JSON log lines and the child's markers
        stderr=errors,  # a file: a full pipe would stall the child
        text=True,
    )
    watchdog = threading.Timer(300, child.kill)  # a stuck child must not hang the suite
    watchdog.start()
    try:
        markers = []
        assert child.stdout is not None
        for line in child.stdout:
            if line.strip() in ("TURN1", "ADDED"):
                markers.append(line.strip())
            if line.strip() == "ADDED":
                break
        # Turn 2's add_to_cart reached core; the process is now inside the model call.
        assert markers == ["TURN1", "ADDED"], (tmp_path / "child.err").read_text("utf-8")
        child.kill()
        child.wait(timeout=30)
    finally:
        watchdog.cancel()
        if child.poll() is None:
            child.kill()
            child.wait(timeout=30)
        if child.stdout is not None:
            child.stdout.close()
        errors.close()
    assert child.returncode != 0  # killed, not a clean exit

    async def resume() -> tuple[Any, dict[str, Any]]:
        async with stack(core_dsn, FakeLLM()) as agent:
            state = await agent.state(tid)
            return state, await agent.run(tid, "that's all")

    state, resumed = asyncio.run(resume(), loop_factory=asyncio.SelectorEventLoop)
    assert state["table_number"] == 7
    assert resumed["cart"]["id"] == state["cart_id"]
    # Read back from the cart core has, with the add that landed before the kill;
    # nothing is placed until the guest answers it.
    assert resumed["stage"] == "confirming"
    assert {(line["item_id"], line["qty"]) for line in resumed["cart"]["lines"]} == {
        (items["paneer-tikka"], 1),
        (items["sweet-lassi"], 2),
    }


async def test_conversations_are_forgotten_when_asked_or_when_old(
    db: str, server: MCPServer
) -> None:
    """I7: what a guest said is kept here too, not only in core's transcript."""
    async with open_checkpointer(db, CHECKPOINT_SCHEMA) as saver:

        async def stored() -> dict[str, int]:
            """How many rows of the three checkpoint tables mention each thread."""
            assert isinstance(saver.conn, AsyncConnectionPool)
            async with saver.conn.connection() as conn:
                rows = await conn.execute(
                    "SELECT thread_id, count(*) AS n FROM ("
                    " SELECT thread_id FROM checkpoints"
                    " UNION ALL SELECT thread_id FROM checkpoint_blobs"
                    " UNION ALL SELECT thread_id FROM checkpoint_writes) t GROUP BY thread_id"
                )
                return {r["thread_id"]: r["n"] for r in await rows.fetchall()}

        fake = FakeLLM()
        agent = Agent(checkpointer=saver, llm=fake, models=MODELS, mcp=InProcessMcp(server))
        asked, old, recent = thread(), thread(), thread()
        for tid in (asked, old, recent):
            fake.add("router", say("smalltalk"))
            await agent.run(tid, "mera naam Asha hai")
        assert set(await stored()) >= {asked, old, recent}

        await saver.adelete_thread(asked)
        async with saver.conn.connection() as conn:
            await conn.execute(
                "UPDATE checkpoints SET checkpoint = jsonb_set(checkpoint, '{ts}', to_jsonb("
                "(now() - interval '31 days')::text)) WHERE thread_id = %s",
                (old,),
            )
        assert await forget_older_than(saver, 30) == 1
        left = await stored()
        assert recent in left
        assert not {asked, old} & set(left)
