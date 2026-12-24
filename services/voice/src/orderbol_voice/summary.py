"""After a call: two sentences for the owner's call log about what happened in it.

Written by the agent's small model from the transcript. What it used is added to the
call's usage and cost. Doing it twice changes nothing: core keeps the first summary."""

from __future__ import annotations

import logging

from orderbol_voice.clients import AgentClient, CallsClient, ServiceError
from orderbol_voice.costs import with_summary

log = logging.getLogger("orderbol.voice")


async def summarise(calls: CallsClient, agent: AgentClient, call_id: str) -> None:
    try:
        call = await calls.detail(call_id)
    except ServiceError as err:
        if err.status == 404:  # deleted by the guest in the meantime
            return
        raise
    turns = [{"role": t["role"], "text": t["text"]} for t in call["transcript"]]
    if call["summary"] is not None or not any(t["role"] == "guest" for t in turns):
        return
    made = await agent.summary(turns)
    if made is None:
        log.info("no summary: the agent has no language model", extra={"call_id": call_id})
        return
    usage, paise = with_summary(
        call["usage"], made["model"], made["input_tokens"], made["output_tokens"]
    )
    await calls.save_summary(
        call_id, summary=made["summary"], usage=usage, cost_estimate_paise=paise
    )
