"""Barge-in (P06): the thread's memory holds what the guest heard, and a read-back
the guest did not hear to the end does not count as heard (I3)."""

import json
import secrets
import uuid
from typing import Any

import httpx2
from agent_testkit import kinds, thread
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from mcp.server import MCPServer

from orderbol_agent.graph import merge_messages
from orderbol_agent.llm import FakeLLM, call, say
from orderbol_agent.main import create_app
from orderbol_agent.runner import Agent
from orderbol_agent.settings import Settings
from orderbol_ordering.tools import InProcessMcp


def test_heard_cuts_the_last_assistant_message_only() -> None:
    old = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "Namaste! Aaj kya lenge?"},
        {"role": "user", "content": "2 naan"},
        {"role": "assistant", "content": "Do butter naan add kiye. Aur kuch chahiye?"},
    ]
    new = merge_messages(old, [{"op": "heard", "content": "Do butter naan add kiye."}])
    assert new[:3] == old[:3]
    assert new[3] == {
        "role": "assistant",
        "content": "Do butter naan add kiye.",
        "interrupted": "1",
    }
    assert merge_messages(old, [{"role": "user", "content": "x"}])[-1]["content"] == "x"
    assert merge_messages([], [{"op": "heard", "content": "x"}]) == []


async def _order(agent: Agent, fake: FakeLLM, items: dict[str, str], tid: str) -> None:
    fake.add("router", say("order"))
    fake.add(
        "order",
        call("add_to_cart", item_id=items["butter-naan"], qty=2),
        say("Do butter naan add kiye. Aur kuch?"),
    )
    await agent.run(tid, "do butter naan", channel="dine_in", table_number=3)


async def test_interrupted_reply_is_cut_in_memory(
    agent: Agent, fake: FakeLLM, items: dict[str, str]
) -> None:
    tid = thread()
    await _order(agent, fake, items, tid)
    result = await agent.heard(tid, "Do butter naan add kiye.")
    assert result == {"truncated": True, "readback_voided": False}
    messages = (await agent.state(tid))["messages"]
    assert messages[-1]["content"] == "Do butter naan add kiye."
    # everything heard: nothing to cut
    assert (await agent.heard(tid, "Do butter naan add kiye."))["truncated"] is False


async def test_an_interrupted_readback_is_read_again_before_placing(
    agent: Agent, fake: FakeLLM, items: dict[str, str]
) -> None:
    tid = thread()
    await _order(agent, fake, items, tid)
    first = await agent.run(tid, "bas itna")
    assert first["stage"] == "confirming"
    # The guest talked over the read-back: only its first words were played.
    voided = await agent.heard(tid, first["reply"].split(".")[0] + ".")
    assert voided == {"truncated": True, "readback_voided": True}

    again = await agent.run(tid, "haan")
    assert again["stage"] == "confirming"  # read back again, not placed
    assert len(kinds(again["events"], "readback")) == 1
    assert not kinds(again["events"], "placed")
    placed = await agent.run(tid, "haan")
    assert placed["stage"] == "placed"


async def test_voice_stream_and_heard_over_http(
    saver: AsyncPostgresSaver, server: MCPServer, items: dict[str, str]
) -> None:
    settings = Settings(
        internal_token_agent=secrets.token_hex(24),
        internal_token_gateway=secrets.token_hex(24),
        internal_token_voice=secrets.token_hex(24),
        database_url="",
        openai_api_key="",
        anthropic_api_key="",
    )
    voice: Any = {"authorization": f"Bearer {settings.internal_token_voice.get_secret_value()}"}
    gateway: Any = {"authorization": f"Bearer {settings.internal_token_gateway.get_secret_value()}"}
    fake = FakeLLM()
    fake.add("router", say("order"))
    fake.add(
        "order",
        call("add_to_cart", item_id=items["masala-chai"], qty=1),
        say("Ek masala chai. Aur kuch?"),
    )
    app = create_app(settings, llm=fake, mcp=InProcessMcp(server), checkpointer=saver)
    tid = f"call:{uuid.uuid4()}"
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://a") as http,
    ):
        body = {"thread_id": tid, "text": "ek masala chai", "channel": "takeaway"}
        assert (
            await http.post("/internal/turn/stream", json=body, headers=gateway)
        ).status_code == 403
        await http.post("/internal/turn/stream", json=body, headers=voice)
        resp = await http.post("/internal/turn/stream", json={**body, "text": "bas"}, headers=voice)
        frames = [f for f in resp.text.split("\n\n") if f]
        events = [(f.split("\n")[0][7:], json.loads(f.split("\n")[1][6:])) for f in frames]
        assert [k for k, _ in events][-1] == "done"
        assert "readback" in [k for k, _ in events]  # the cart panel shows the read-back
        assert all(
            {"model", "input_tokens", "output_tokens"} <= set(data)
            for kind, data in events
            if kind == "llm"
        )
        cut = await http.post(
            f"/internal/threads/{tid}/heard", json={"text": "Aapka order:"}, headers=voice
        )
        assert cut.json() == {"truncated": True, "readback_voided": True}
        denied = await http.post(
            f"/internal/threads/{tid}/heard", json={"text": "x"}, headers=gateway
        )
        assert denied.status_code == 403
