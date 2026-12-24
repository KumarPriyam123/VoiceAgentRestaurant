"""WhatsApp to the number a guest calls from (P15): offered once, stored only after a clear
yes to a question that was heard to its end (I7)."""

from __future__ import annotations

from typing import Any

import pytest
from agent_testkit import thread
from core_testkit import fetch_all
from sqlalchemy import select, text

from orderbol_agent.llm import FakeLLM, call, say
from orderbol_agent.runner import Agent
from orderbol_core.schema import guest_contacts, orders

pytestmark = pytest.mark.pg

CALLER = "919811122233"
OFFER = "2 2 3 3"


async def _placed(agent: Agent, fake: FakeLLM, items: dict[str, str], tid: str) -> dict[str, Any]:
    fake.add("router", say("order"))
    fake.add("order", call("add_to_cart", item_id=items["kheer"], qty=1), say("Ek kheer add ki."))
    await agent.run(tid, "ek kheer", caller_phone=CALLER)
    await agent.run(tid, "bas itna", caller_phone=CALLER)
    placed = await agent.run(tid, "haan", caller_phone=CALLER)
    assert placed["stage"] == "placed"
    return placed


async def _contacts(db: str) -> list[Any]:
    return list(await fetch_all(db, select(guest_contacts)))


async def _conversation(db: str, tid: str) -> bytes:
    """All that LangGraph has stored about one conversation."""
    parts = text(
        "SELECT convert_to(checkpoint::text, 'UTF8') AS part"
        " FROM langgraph.checkpoints WHERE thread_id = :tid"
        " UNION ALL SELECT blob FROM langgraph.checkpoint_blobs WHERE thread_id = :tid"
        " UNION ALL SELECT blob FROM langgraph.checkpoint_writes WHERE thread_id = :tid"
    ).bindparams(tid=tid)
    return b"".join(bytes(row.part or b"") for row in await fetch_all(db, parts))


async def test_after_the_order_the_calling_number_is_offered_and_kept_only_after_yes(
    agent: Agent, fake: FakeLLM, items: dict[str, str], db: str
) -> None:
    tid = thread()
    placed = await _placed(agent, fake, items, tid)
    assert OFFER in placed["reply"]
    assert "WhatsApp" in placed["reply"]
    assert await _contacts(db) == []
    # Before the yes the number is nowhere, not even in the stored conversation.
    stored = await _conversation(db, tid)
    assert b"kheer" in stored
    assert CALLER[2:].encode() not in stored

    saved = await agent.run(tid, "haan ji", caller_phone=CALLER)
    assert "order confirmation" in saved["reply"]
    [contact] = await _contacts(db)
    assert contact.whatsapp_consent is True
    [order] = await fetch_all(db, select(orders))
    assert order.phone_hash == contact.phone_hash


async def test_a_no_is_not_asked_again(
    agent: Agent, fake: FakeLLM, items: dict[str, str], db: str
) -> None:
    tid = thread()
    await _placed(agent, fake, items, tid)
    refused = await agent.run(tid, "nahi", caller_phone=CALLER)
    assert "save nahi kiya" in refused["reply"]
    again = await _placed(agent, fake, items, tid)
    assert OFFER not in again["reply"]
    assert await _contacts(db) == []
    # ... unless the guest brings it up
    asked = await agent.run(tid, "WhatsApp pe link bhej do", caller_phone=CALLER)
    assert OFFER in asked["reply"]


async def test_another_number_can_be_given_instead(agent: Agent, db: str) -> None:
    tid = thread()
    offer = await agent.run(tid, "WhatsApp pe link bhej dena", caller_phone=CALLER)
    assert OFFER in offer["reply"]
    other = await agent.run(tid, "nahi, 98765 43210 par", caller_phone=CALLER)
    assert "9 8 7 6 5, 4 3 2 1 0" in other["reply"]
    assert await _contacts(db) == []
    await agent.run(tid, "haan", caller_phone=CALLER)
    assert len(await _contacts(db)) == 1
    # It is the number that was said: the calling one, once agreed to, is a second contact.
    second = thread()
    await agent.run(second, "WhatsApp pe link bhej dena", caller_phone=CALLER)
    await agent.run(second, "haan", caller_phone=CALLER)
    assert len(await _contacts(db)) == 2


async def test_going_on_with_the_order_lets_the_offer_lapse(
    agent: Agent, fake: FakeLLM, items: dict[str, str], db: str
) -> None:
    tid = thread()
    await agent.run(tid, "WhatsApp pe link bhej dena", caller_phone=CALLER)
    fake.add("router", say("order"))
    fake.add("order", call("add_to_cart", item_id=items["kheer"], qty=1), say("Ek kheer add ki."))
    added = await agent.run(tid, "ek kheer bhi dena", caller_phone=CALLER)
    assert added["cart"] is not None  # the guest is not held up by the question
    await agent.run(tid, "bas itna", caller_phone=CALLER)
    placed = await agent.run(tid, "haan", caller_phone=CALLER)
    assert placed["stage"] == "placed"  # this yes was for the order, not for WhatsApp
    assert await _contacts(db) == []


async def test_a_yes_spoken_over_the_question_is_no_consent(agent: Agent, db: str) -> None:
    tid = thread()
    offer = await agent.run(tid, "WhatsApp pe link bhej dena", caller_phone=CALLER)
    await agent.heard(tid, offer["reply"][:20])
    again = await agent.run(tid, "haan", caller_phone=CALLER)
    assert OFFER in again["reply"]
    assert await _contacts(db) == []
    await agent.run(tid, "haan", caller_phone=CALLER)
    assert len(await _contacts(db)) == 1


async def test_the_same_holds_for_a_number_the_guest_spoke(agent: Agent, db: str) -> None:
    """P09's way, which had this hole: the digits were heard, what we would send was not."""
    tid = thread()
    question = await agent.run(tid, "mera WhatsApp number 98765 43210 hai")
    digits = "9 8 7 6 5, 4 3 2 1 0"
    assert digits in question["reply"]
    await agent.heard(tid, question["reply"][: question["reply"].index(digits) + len(digits)])
    again = await agent.run(tid, "haan")
    assert digits in again["reply"]
    assert await _contacts(db) == []
    await agent.run(tid, "haan")
    assert len(await _contacts(db)) == 1


async def test_without_a_known_number_the_guest_is_asked_for_one(agent: Agent) -> None:
    asked = await agent.run(thread(), "WhatsApp pe link bhej dena", caller_phone=None)
    assert "10-digit" in asked["reply"]
