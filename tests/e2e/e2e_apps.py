"""The agent and voice services as they run in production, but with a scripted language
model and fake speech engines: a whole call without a key, a microphone or a rupee.

Started by ``tests/e2e/run.py`` with uvicorn; every other service runs unchanged.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

from fastapi import FastAPI

from orderbol_agent import main as agent_main
from orderbol_agent.llm import FakeLLM, FakeRequest, LLMResponse, call, say
from orderbol_core.seed import build_rows, load_menu
from orderbol_voice import main as voice_main
from orderbol_voice.fakes import FakeStt, FakeTts
from orderbol_voice.vad import EnergyVad

# What the guest says, turn by turn; the guest in run.py speaks this many times.
SAID = ("do butter naan dena", "bas itna", "haan")
# By phone one more: yes to WhatsApp messages to the number the guest calls from.
SAID_BY_PHONE = (*SAID, "haan ji")
BY_PHONE = "E2E_BY_PHONE"
MANY_CALLS = 200


def _take_the_order(request: FakeRequest) -> LLMResponse:
    if request.messages[-1]["role"] == "tool":
        return say("Do butter naan likh liye. Aur kuch?")
    [naan] = [r["id"] for r in build_rows(load_menu()).items if r["slug"] == "butter-naan"]
    return call("add_to_cart", item_id=str(naan), qty=2)


def agent_app() -> FastAPI:
    summary = say("Wanted two butter naan. The order was placed.")
    llm = FakeLLM({"router": say("order"), "order": _take_the_order, "summary": summary})
    return agent_main.create_app(llm=llm)


def _said() -> Iterator[str]:
    for _ in range(MANY_CALLS):
        yield from SAID_BY_PHONE if os.environ.get(BY_PHONE) else SAID


def voice_app() -> FastAPI:
    # Delays of the size the real engines have, so that the trace looks like a call.
    stt, tts = FakeStt(_said(), delay_s=0.25), FakeTts(delay_s=0.15)
    return voice_main.create_app(stt=stt, tts=tts, vad=EnergyVad)
