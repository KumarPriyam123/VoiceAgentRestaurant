"""P12: one guest turn as spans, from the model calls down to core, without its words."""

import uuid
from typing import Any

import pytest
from agent_testkit import thread

from orderbol_agent.llm import FakeLLM, call, say
from orderbol_agent.runner import Agent
from pycommon.log import call_id_var

pytestmark = pytest.mark.pg


async def test_a_turn_is_traced_without_what_was_said(
    agent: Agent, fake: FakeLLM, items: dict[str, str], exported_spans: Any
) -> None:
    fake.add("router", say("order"))
    fake.add(
        "order",
        call("add_to_cart", item_id=items["butter-chicken"], qty=2),
        say("Do butter chicken likh liya, aur kuch?"),
    )
    call_id = str(uuid.uuid4())
    token = call_id_var.set(call_id)
    try:
        await agent.run(thread(), "mera naam Zubeida hai, do butter chicken")
    finally:
        call_id_var.reset(token)

    [router] = exported_spans.named("chat fake-small")
    orders = exported_spans.named("chat fake-large")
    assert len(orders) == 2
    assert orders[0].attributes["gen_ai.usage.input_tokens"] == 10
    assert orders[0].attributes["gen_ai.usage.output_tokens"] == 5
    assert router.attributes["call_id"] == call_id
    assert any("add_to_cart" in s.name for s in exported_spans.spans)  # the MCP call
    assert any(s.name == "POST /carts/{cart_id}/lines" for s in exported_spans.spans)  # core

    assert all(s.attributes["call_id"] == call_id for s in exported_spans.spans)
    everything = exported_spans.text().lower()
    for word in ("zubeida", "mera naam", "butter chicken", "likh liya"):
        assert word not in everything, word
