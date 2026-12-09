"""What the guest hears: voice-ready sentences, allergy handling (I5), handoff."""

import pytest
from agent_testkit import kinds, thread, tool_calls

from orderbol_agent.llm import FakeLLM, call, say
from orderbol_agent.runner import Agent

pytestmark = pytest.mark.pg


async def test_allergy_question_states_the_list_and_hands_off(
    agent: Agent, fake: FakeLLM, items: dict[str, str]
) -> None:
    fake.add(
        "qa",
        call("get_item", item_id=items["butter-chicken"]),
        # A model that gets it wrong: the guard replaces the claim, it is never spoken.
        say("Butter chicken lists dairy and nuts. Don't worry, it is completely safe for you."),
    )
    result = await agent.run(thread(), "Does butter chicken have nuts? I have a nut allergy.")
    spoken = [e["text"] for e in kinds(result["events"], "text")]
    assert not any("safe" in s.lower() for s in spoken)
    assert spoken[0] == "Butter chicken lists dairy and nuts."
    assert "check with our staff" in spoken[1]
    [staff] = tool_calls(result["events"], "request_staff")
    assert staff["ok"]
    assert staff["by"] == "code"
    assert result["stage"] == "handoff"
    assert "staff member will confirm" in result["reply"]
    assert kinds(result["events"], "guard") == [
        {"type": "guard", "kind": "allergen_claim", "count": 1}
    ]
    assert kinds(result["events"], "handoff") == [
        {"type": "handoff", "reason": "allergy", "ok": True}
    ]
    # The model saw the restaurant's allergen policy in its instructions.
    qa = next(r for r in fake.requests if r.purpose == "qa")
    assert "Never say a dish is safe" in qa.system


async def test_replies_are_short_and_plain(agent: Agent, fake: FakeLLM) -> None:
    fake.add("router", say("question"))
    fake.add(
        "qa",
        say(
            "**Sure!** We have:\n- Paneer Tikka\n- Hara Bhara Kabab\n1. Aloo Tikki\n"
            "What would you like?"
        ),
    )
    result = await agent.run(thread(), "what starters do you have")
    sentences = [e["text"] for e in kinds(result["events"], "text")]
    assert len(sentences) == 2
    assert sentences == ["Sure!", "We have:"]
    assert not any(ch in result["reply"] for ch in "*#-\n")


async def test_guest_asking_for_a_person_gets_one(agent: Agent) -> None:
    result = await agent.run(
        thread(), "can I talk to the manager", channel="dine_in", table_number=3
    )
    [staff] = tool_calls(result["events"], "request_staff")
    assert staff["ok"]
    assert result["stage"] == "handoff"


async def test_offtopic_and_greeting_use_fixed_replies(agent: Agent, fake: FakeLLM) -> None:
    tid = thread()
    hello = await agent.run(tid, "namaste")
    assert hello["reply"] == "Namaste! Aap kya order karna chahenge?"
    fake.add("router", say("offtopic"))
    weather = await agent.run(tid, "what's the cricket score today")
    assert "Chulha & Co." in weather["reply"]
    assert [r.purpose for r in fake.requests] == ["router"]


async def test_a_broken_model_hands_off_instead_of_guessing(agent: Agent, fake: FakeLLM) -> None:
    from orderbol_agent.llm import FakeRequest, LLMError, LLMResponse

    def down(request: FakeRequest) -> LLMResponse:
        raise LLMError("provider down")

    fake.add("router", say("order"))
    fake.add("order", down)
    result = await agent.run(thread(), "2 rumali roti")
    assert result["stage"] == "handoff"
    assert tool_calls(result["events"], "request_staff")
    assert result["reply"].startswith("Sorry")
