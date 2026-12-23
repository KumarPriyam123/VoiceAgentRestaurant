"""Collects scripted calls from core's call log and scores them.

Each pipeline's newest finished call of each script counts; older ones are repeats.

Voice-to-voice latency is measured the same way for both pipelines: from the end of the
guest's speech until the first audio of the reply exists on the server side
(``tts_first_audio``; for pipeline B, when the model's audio starts going out). The last
hop to the browser and its audio buffer are not included: the model's audio in pipeline B
reaches the browser without passing through our service, so it cannot be timed there.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx2

from orderbol_core.store.calls import nearest_rank, stage_durations
from orderbol_evals.agent.dataset import MenuIndex
from orderbol_evals.agent.metrics import cart_lines
from orderbol_evals.voice.dataset import Script, Scripts

PIPELINES = ("A", "B")
LOG_LIMIT = 500  # the most core returns
LATENCY_STAGE = "tts_first_audio_ms"


@dataclass(frozen=True)
class ScriptedCall:
    call: dict[str, Any]
    cart: dict[str, Any] | None
    repeats: int  # older calls of the same script on the same pipeline


def collect(
    core: httpx2.Client, scripts: Scripts, *, since: dt.datetime | None = None
) -> dict[tuple[str, str], ScriptedCall]:
    """(pipeline, script id) -> the call to score."""
    wanted = {s.id for s in scripts.scripts}
    found: dict[tuple[str, str], ScriptedCall] = {}
    for pipeline in PIPELINES:
        log = core.get("/calls", params={"pipeline": pipeline, "limit": LOG_LIMIT})
        log.raise_for_status()
        by_script: dict[str, list[dict[str, Any]]] = {}
        for call in log.json()["calls"]:  # newest first
            started = dt.datetime.fromisoformat(call["started_at"])
            if (
                call["script_id"] in wanted
                and call["ended_at"] is not None
                and call["consent_played"]
                and (since is None or started >= since)
            ):
                by_script.setdefault(call["script_id"], []).append(call)
        for script_id, calls in by_script.items():
            cart = None
            if calls[0]["cart_id"] is not None:
                answer = core.get(f"/carts/{calls[0]['cart_id']}")
                answer.raise_for_status()
                cart = answer.json()
            found[pipeline, script_id] = ScriptedCall(calls[0], cart, len(calls) - 1)
    return found


def score(script: Script, scripted: ScriptedCall, menu: MenuIndex) -> dict[str, Any]:
    call, cart = scripted.call, scripted.cart
    expected = cart_lines([line.model_dump() for line in script.expect.cart], menu, "item")
    ordered = [
        {
            "item": menu.slug_of[line["item_id"]],
            "qty": line["qty"],
            "options": [o["slug"] for o in line["options"]],
        }
        for line in (cart["lines"] if cart is not None else [])
    ]
    actual = cart_lines(ordered, menu, "item")
    placed = cart is not None and cart["status"] == "ordered"
    marks = call["latency_marks"]
    cut = sum(1 for m in marks if m.get("truncated"))
    finished = call["outcome"] not in ("error", "timeout")
    return {
        "script": script.id,
        "tags": list(script.tags),
        "cart_match": actual == expected,
        "placed_as_expected": placed == script.expect.placed,
        "outcome": call["outcome"],
        "expected_cart": [list(x) for x in expected],
        "actual_cart": [list(x) for x in actual],
        # Handled: the guest cut at least one reply short, and the order came out right.
        "interruption_handled": (
            None
            if script.interrupt is None
            else cut > 0 and finished and actual == expected and placed == script.expect.placed
        ),
        "replies_cut_short": cut,
        "guest_turns": len(marks),
        "latency_ms": [
            ms for m in marks if (ms := stage_durations(m).get(LATENCY_STAGE)) is not None
        ],
        "cost_paise": call["cost_estimate_paise"],
        "prices_as_of": (call.get("usage") or {}).get("prices_as_of"),
        "repeats": scripted.repeats,
    }


def summarize(pipeline: str, scores: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    latencies = [ms for s in scores for ms in s["latency_ms"]]
    costs = [s["cost_paise"] for s in scores]
    interruptions = [
        s["interruption_handled"] for s in scores if s["interruption_handled"] is not None
    ]
    return {
        "pipeline": pipeline,
        "calls": len(scores),
        "cart_match": sum(s["cart_match"] for s in scores),
        "placed_as_expected": sum(s["placed_as_expected"] for s in scores),
        "interruptions": len(interruptions),
        "interruptions_handled": sum(interruptions),
        "latency_ms": {
            "n": len(latencies),
            "p50": nearest_rank(latencies, 0.5),
            "p95": nearest_rank(latencies, 0.95),
        },
        # No mean over the calls that happen to have an estimate: all or nothing.
        "mean_cost_paise": (
            round(sum(costs) / len(costs), 1) if costs and None not in costs else None
        ),
        "repeated_calls": sum(s["repeats"] for s in scores),
    }


def missing(scripts: Scripts, found: Mapping[tuple[str, str], ScriptedCall]) -> list[str]:
    return [
        f"{pipeline}/{s.id}"
        for pipeline in PIPELINES
        for s in scripts.scripts
        if (pipeline, s.id) not in found
    ]
