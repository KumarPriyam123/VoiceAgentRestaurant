"""The summary written after a call, and what it adds to the call's cost."""

from typing import Any

import pytest

from orderbol_voice.costs import pipeline_a
from orderbol_voice.fakes import FakeAgent, FakeCalls
from orderbol_voice.summary import summarise

MADE = {
    "summary": "Wanted two butter naan. The order was placed.",
    "model": "gpt-6-luna",
    "input_tokens": 3_000,
    "output_tokens": 40,
}


async def finished_call(calls: FakeCalls, *turns: tuple[str, str]) -> tuple[str, int]:
    call_id = await calls.create(pipeline="A", channel="takeaway", table_number=None)
    await calls.consent(call_id)
    for role, text in turns:
        await calls.turn(call_id, role, text)
    cost = pipeline_a(
        stt="sarvam-saaras-v4-codemix",
        stt_ms=24_000,
        tts="sarvam-bulbul-v4-flash",
        tts_chars=640,
        llm={"gpt-6.2-sol": (12_000, 600)},
    )
    assert cost.paise is not None
    await calls.end(
        call_id,
        outcome="placed",
        cart_id=None,
        recording_path=None,
        cost_estimate_paise=cost.paise,
        usage=cost.usage(),
    )
    return call_id, cost.paise


async def test_the_summary_is_stored_and_its_tokens_are_counted() -> None:
    calls, agent = FakeCalls(), FakeAgent()
    agent.summaries = [dict(MADE)]
    call_id, before = await finished_call(calls, ("guest", "do butter naan"))

    await summarise(calls, agent, call_id)
    call = calls.calls[call_id]
    assert call.summary == MADE["summary"]
    assert call.ended is not None
    items = [line["item"] for line in call.ended["usage"]["lines"]]
    assert items[-2:] == ["summary_in", "summary_out"]
    # by hand: (3,000 x 0.10 + 40 x 0.50) / 1e6 USD x 93.0431 = 0.0298 rupees = 2.98 paise,
    # on 426.73 paise before; the whole call is rounded up once.
    assert (before, call.ended["cost_estimate_paise"]) == (427, 430)


async def test_a_second_run_changes_nothing() -> None:
    calls, agent = FakeCalls(), FakeAgent()
    agent.summaries = [dict(MADE), dict(MADE, summary="something else")]
    call_id, _ = await finished_call(calls, ("guest", "do butter naan"))
    await summarise(calls, agent, call_id)
    once = dict(calls.calls[call_id].ended or {})
    await summarise(calls, agent, call_id)
    assert calls.calls[call_id].summary == MADE["summary"]
    assert calls.calls[call_id].ended == once
    assert len(agent.summaries) == 1  # the model was not asked again


@pytest.mark.parametrize("turns", [(), (("assistant", "Namaste"),)])
async def test_a_call_in_which_the_guest_said_nothing_gets_none(turns: Any) -> None:
    calls, agent = FakeCalls(), FakeAgent()
    agent.summaries = [dict(MADE)]
    call_id, _ = await finished_call(calls, *turns)
    await summarise(calls, agent, call_id)
    assert calls.calls[call_id].summary is None
    assert agent.summaries  # no tokens spent
