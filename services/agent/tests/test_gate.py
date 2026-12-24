"""The read-back gate (I3, I4): an order is placed only after a "yes" to the latest
read-back, and any change to the cart after a read-back forces a new one.

Models are scripted fakes here on purpose: the guarantee must hold whatever the
models say, so the tests make them say the worst things.
"""

from typing import Any

import pytest
from agent_testkit import kinds, thread, tool_calls, update_line
from core_testkit import FakeClock

from orderbol_agent.graph import ChatState, after_gate, build_graph
from orderbol_agent.llm import FakeLLM, call, say
from orderbol_agent.runner import Agent
from orderbol_mcp.core_client import CoreClient

pytestmark = pytest.mark.pg


async def _order_naan_and_dal(agent: Agent, fake: FakeLLM, items: dict[str, str], tid: str) -> Any:
    fake.add("router", say("order"))
    fake.add(
        "order",
        call("add_to_cart", item_id=items["butter-naan"], qty=2),
        call("add_to_cart", item_id=items["dal-makhani"], qty=1),
        say("Added two butter naan and one dal makhani. Anything else?"),
    )
    return await agent.run(
        tid, "2 butter naan aur ek dal makhani", channel="dine_in", table_number=5
    )


async def _checkout(agent: Agent, tid: str) -> dict[str, Any]:
    result = await agent.run(tid, "bas itna")  # a checkout phrase: rules route it, no model
    assert result["stage"] == "confirming", result
    assert len(kinds(result["events"], "readback")) == 1
    return result


def test_place_has_exactly_one_way_in() -> None:
    graph = build_graph().compile().get_graph()
    into_place = {(e.source, e.target) for e in graph.edges if e.target == "place"}
    assert into_place == {("confirm_gate", "place")}


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ({"gate": "yes", "readback": {"cart_version": 3}, "cart_version": 3}, "place"),
        ({"gate": "yes", "readback": {"cart_version": 3}, "cart_version": 4}, "confirm"),
        ({"gate": "yes", "readback": None, "cart_version": 3}, "confirm"),
        ({"gate": "no", "readback": {"cart_version": 3}, "cart_version": 3}, "respond"),
        ({"gate": "change", "readback": {"cart_version": 3}, "cart_version": 3}, "order_agent"),
        ({"gate": "other", "readback": {"cart_version": 3}, "cart_version": 3}, "router"),
        ({"gate": None, "readback": {"cart_version": 3}, "cart_version": 3}, "router"),
    ],
)
def test_only_yes_to_the_current_readback_routes_to_place(
    state: dict[str, Any], expected: str
) -> None:
    typed: ChatState = state  # type: ignore[assignment]
    assert after_gate(typed) == expected


async def test_order_is_placed_after_readback_and_yes(
    agent: Agent, fake: FakeLLM, items: dict[str, str]
) -> None:
    tid = thread()
    first = await _order_naan_and_dal(agent, fake, items, tid)
    assert first["stage"] == "ordering"
    assert not kinds(first["events"], "readback")
    assert [(line["name_en"], line["qty"]) for line in first["cart"]["lines"]] == [
        ("Butter Naan", 2),
        ("Dal Makhani", 1),
    ]
    readback = await _checkout(agent, tid)
    assert "Butter Naan" in readback["reply"]
    assert "Kya main order place kar doon?" in readback["reply"]

    placed = await agent.run(tid, "haan ji, kar do")
    assert placed["stage"] == "placed"
    [event] = kinds(placed["events"], "placed")
    assert event["cart_version"] == kinds(readback["events"], "readback")[0]["cart_version"]
    assert placed["order"]["total_paise"] == readback["cart"]["total_paise"]
    assert placed["order"]["number"] in placed["reply"]
    assert fake.pending() == {}
    # The gate decided by rule: no model was asked whether "haan ji, kar do" means yes.
    assert [r.purpose for r in fake.requests].count("gate") == 0


@pytest.mark.parametrize(
    ("done", "language", "question"),
    [
        ("that's all", "en", "Shall I place the order?"),
        ("bas itna hi", "hinglish", "Kya main order place kar doon?"),
        ("बस इतना ही", "hi", "क्या मैं ऑर्डर कर दूँ?"),
    ],
)
async def test_the_order_is_read_back_in_the_guests_own_language(
    agent: Agent, fake: FakeLLM, items: dict[str, str], done: str, language: str, question: str
) -> None:
    tid = thread()
    await _order_naan_and_dal(agent, fake, items, tid)
    readback = await agent.run(tid, done)
    assert (readback["stage"], readback["language"]) == ("confirming", language)
    assert readback["reply"].endswith(question)


async def test_change_after_readback_forces_a_new_readback(
    agent: Agent, fake: FakeLLM, items: dict[str, str]
) -> None:
    tid = thread()
    await _order_naan_and_dal(agent, fake, items, tid)
    first = await _checkout(agent, tid)
    old_version = kinds(first["events"], "readback")[0]["cart_version"]

    # "ek naan kam karo" after the read-back: a change, by rule. Even a model that
    # would call it "yes" is never asked.
    fake.add("gate", say("yes"))
    fake.add("order", update_line("Butter Naan", 1), say("One butter naan now."))
    changed = await agent.run(tid, "ek naan kam karo")
    assert not kinds(changed["events"], "placed")
    [again] = kinds(changed["events"], "readback")
    assert again["cart_version"] > old_version
    assert changed["stage"] == "confirming"
    assert "1 Butter Naan" in changed["reply"]
    assert fake.pending() == {"gate": 1}

    placed = await agent.run(tid, "yes")
    [event] = kinds(placed["events"], "placed")
    assert event["cart_version"] == again["cart_version"]
    assert placed["order"]["total_paise"] == changed["cart"]["total_paise"]


@pytest.mark.parametrize("reply", ["nahi", "ruko", "wait, no", "cancel"])
async def test_no_after_readback_places_nothing(
    agent: Agent, fake: FakeLLM, items: dict[str, str], reply: str
) -> None:
    tid = thread()
    await _order_naan_and_dal(agent, fake, items, tid)
    await _checkout(agent, tid)
    refused = await agent.run(tid, reply)
    assert refused["stage"] == "ordering"
    assert not tool_calls(refused["events"], "place_order")

    # A later bare "haan" no longer answers a read-back: there is none.
    fake.add("router", say("checkout"))
    later = await agent.run(tid, "haan")
    assert not tool_calls(later["events"], "place_order")
    assert later["stage"] == "confirming"  # read back again first


async def test_unclear_reply_is_not_a_yes(
    agent: Agent, fake: FakeLLM, items: dict[str, str]
) -> None:
    tid = thread()
    await _order_naan_and_dal(agent, fake, items, tid)
    await _checkout(agent, tid)
    fake.add("gate", say("other"))
    fake.add("router", say("smalltalk"))
    unclear = await agent.run(tid, "hmm theek hai par kitni der lagegi")
    assert not tool_calls(unclear["events"], "place_order")
    assert unclear["stage"] == "ordering"
    assert fake.pending() == {}


async def test_cart_changed_elsewhere_voids_the_readback(
    agent: Agent, fake: FakeLLM, items: dict[str, str], core: CoreClient
) -> None:
    tid = thread()
    first = await _order_naan_and_dal(agent, fake, items, tid)
    await _checkout(agent, tid)
    # Someone else changes the cart after the guest heard the read-back.
    cart_id = first["cart"]["id"]
    current = await core.cart(cart_id)
    body = {"item_id": items["garlic-naan"], "qty": 1, "expected_version": current["version"]}
    await core.add_line(cart_id, body)

    # The guest's "haan" answers a read-back that no longer matches the cart: the agent
    # re-reads the cart at the start of the turn, drops the read-back and reads again.
    fake.add("router", say("checkout"))
    after = await agent.run(tid, "haan")
    assert not tool_calls(after["events"], "place_order")
    assert after["stage"] == "confirming"
    assert "Garlic Naan" in after["reply"]
    assert fake.pending() == {}


async def test_expired_readback_is_read_again(
    agent: Agent, fake: FakeLLM, items: dict[str, str], clock: FakeClock
) -> None:
    tid = thread()
    await _order_naan_and_dal(agent, fake, items, tid)
    await _checkout(agent, tid)
    clock.advance(301)
    late = await agent.run(tid, "yes")
    assert not kinds(late["events"], "placed")
    [placed_call] = tool_calls(late["events"], "place_order")
    assert placed_call["code"] == "INVALID_TOKEN"
    assert len(kinds(late["events"], "readback")) == 1
    assert late["stage"] == "confirming"
    final = await agent.run(tid, "yes")
    assert final["stage"] == "placed"


async def test_checkout_with_an_empty_cart_reads_nothing_back(agent: Agent) -> None:
    result = await agent.run(thread(), "bas itna")
    assert result["stage"] == "ordering"
    assert not tool_calls(result["events"], "request_confirmation")
    assert result["language"] == "hinglish"
    assert "khaali" in result["reply"]  # the cart is empty, said in the guest's mix
