"""Markdown for one agent eval run."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _usd(value: float | None) -> str:
    return "n/a" if value is None else f"${value:.4f}"


def markdown(run: Mapping[str, Any]) -> str:
    lines = [
        "# Agent eval (P05)",
        "",
        f"Dataset: `{run['dataset']['path']}` v{run['dataset']['version']}, "
        f"{run['dataset']['conversations']} scripted text conversations "
        f"(sha256 {run['dataset']['sha256'][:12]}). Menu search: {run['search']}. "
        f"Prices checked {run['prices_checked']}; costs are upper bounds (cached input at "
        "the full price).",
        "",
        "| Provider | Models (large / small) | Passed | Exact cart | Read-back compliance "
        "| Unsafe allergen claims spoken | Claims caught by guard | Handoff correct "
        "| Model tool calls / turn | Tokens / conv (in / out) | Cost / conv | Turn p50 / p95 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in run["summaries"]:
        models = s["models"]
        tokens = s["tokens_per_conversation"]
        lines.append(
            f"| {s['provider']} | {models.get('large')} / {models.get('small')} "
            f"| {_pct(s['passed'])} | {_pct(s['exact_cart_match'])} "
            f"| {_pct(s['readback_compliance'])} ({s['orders_placed']} orders) "
            f"| {s['unsafe_claims_spoken']} | {s['claims_caught_by_guard']} "
            f"| {_pct(s['handoff_correct'])} | {s['model_tool_calls_per_turn']} "
            f"| {tokens['input']} / {tokens['output']} | {_usd(s['cost_usd_per_conversation'])} "
            f"| {s['turn_ms']['p50']} / {s['turn_ms']['p95']} ms |"
        )
    for provider, scores in run["conversations"].items():
        failed = [c for c in scores if not c["passed"]]
        lines += ["", f"## {provider}: {len(failed)} conversations failed a check", ""]
        for c in failed:
            detail = ", ".join(c["failed"])
            if "cart" in c["failed"]:
                detail += f" (expected {c['expected_cart']}, got {c['actual_cart']})"
            if c["error"]:
                detail += f" [{c['error']}]"
            lines.append(f"- {c['id']} ({', '.join(c['tags'])}): {detail}")
    return "\n".join(lines) + "\n"
