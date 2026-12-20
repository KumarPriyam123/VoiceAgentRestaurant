"""Markdown for one voice pipeline comparison."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

NAMES = {"A": "A: STT, agent, TTS", "B": "B: realtime model"}


def _ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.0f} ms"


def _rupees(paise: float | None) -> str:
    return "n/a" if paise is None else f"₹{paise / 100:.2f}"


def markdown(run: Mapping[str, Any]) -> str:
    data = run["dataset"]
    lines = [
        "# Voice pipeline comparison (P07)",
        "",
        f"Scripts: `{data['path']}` v{data['version']} (sha256 {data['sha256'][:12]}), spoken "
        f"by a person. Setup: {run['setup']}.",
        "",
    ]
    if run["missing"]:
        lines += [f"**Incomplete, not a result:** no call for {', '.join(run['missing'])}.", ""]
    lines += [
        "| Pipeline | Calls | Cart match | Placed (or not) as scripted | Interruptions handled "
        "| Voice to voice p50 / p95 | Mean cost per call |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for s in run["summaries"]:
        n, latency = s["calls"], s["latency_ms"]
        lines.append(
            f"| {NAMES[s['pipeline']]} | {n} | {s['cart_match']}/{n} "
            f"| {s['placed_as_expected']}/{n} "
            f"| {s['interruptions_handled']}/{s['interruptions']} "
            f"| {_ms(latency['p50'])} / {_ms(latency['p95'])} ({latency['n']} turns) "
            f"| {_rupees(s['mean_cost_paise'])} |"
        )
    lines += [
        "",
        "Voice to voice: from the end of the guest's speech to the first audio of the reply on "
        "the server side, without the last hop to the browser. Costs are estimates from list "
        "prices. Percentiles are nearest-rank.",
    ]
    for pipeline, scores in run["calls"].items():
        wrong = [s for s in scores if not (s["cart_match"] and s["placed_as_expected"])]
        repeats = sum(s["repeats"] for s in scores)
        lines += ["", f"## {NAMES[pipeline]}: {len(wrong)} calls went wrong", ""]
        for s in wrong:
            lines.append(
                f"- {s['script']}: expected {s['expected_cart']}, got {s['actual_cart']}; "
                f"call ended as {s['outcome']}"
            )
        if repeats:
            lines.append(f"- {repeats} earlier calls of the same scripts were not scored")
    return "\n".join(lines) + "\n"
