"""Voice phone capture: asks, reads digits back, saves only on clear yes (P09, I7)."""

from __future__ import annotations

import pytest
from agent_testkit import thread
from core_testkit import fetch_all
from sqlalchemy import select

from orderbol_agent.llm import FakeLLM, call, say
from orderbol_agent.runner import Agent
from orderbol_core.schema import guest_contacts, orders

pytestmark = pytest.mark.pg


async def test_voice_phone_capture_reads_digits_back_and_saves_only_after_yes(
    agent: Agent, fake: FakeLLM, items: dict[str, str], db: str
) -> None:
    tid = thread()

    # Guest asks for WhatsApp link before giving digits -> agent asks for 10-digit number.
    r1 = await agent.run(tid, "WhatsApp pe link bhej dena")
    assert "10-digit" in r1["reply"]

    # Guest speaks their number -> agent reads digits back and does NOT save yet.
    r2 = await agent.run(tid, "nine eight seven six five four three two one zero")
    assert "9 8 7 6 5, 4 3 2 1 0" in r2["reply"]
    assert await fetch_all(db, select(guest_contacts)) == []

    # Guest says "no" first -> nothing saved.
    r3 = await agent.run(tid, "nahi galat hai")
    assert "save nahi kiya" in r3["reply"].lower()
    assert await fetch_all(db, select(guest_contacts)) == []

    # Guest speaks the right number, then says "haan" -> saved hashed + encrypted.
    r4 = await agent.run(tid, "98111 22233")
    assert "9 8 1 1 1, 2 2 2 3 3" in r4["reply"]
    assert "order updates" in r4["reply"]
    assert await fetch_all(db, select(guest_contacts)) == []

    r5 = await agent.run(tid, "haan")
    assert "whatsapp" in r5["reply"].lower()
    contacts = await fetch_all(db, select(guest_contacts))
    assert len(contacts) == 1
    assert contacts[0].whatsapp_consent is True
    assert "9811122233" not in str(contacts[0].phone_encrypted)

    # Now place an order on the same thread -> order automatically inherits phone_hash.
    fake.add("router", say("order"))
    fake.add(
        "order", call("add_to_cart", item_id=items["kheer"], qty=1), say("Ek kheer add kar di.")
    )
    added = await agent.run(tid, "ek kheer")
    assert added["cart"] is not None
    await agent.run(tid, "bas itna")
    placed = await agent.run(tid, "haan")
    assert placed["stage"] == "placed"

    order_rows = await fetch_all(db, select(orders))
    assert len(order_rows) == 1
    assert order_rows[0].phone_hash == contacts[0].phone_hash
