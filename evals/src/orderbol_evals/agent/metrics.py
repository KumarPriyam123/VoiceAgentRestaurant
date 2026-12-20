"""Scores for one scripted conversation, and the per-provider summary.

Read-back compliance: every placed order must follow, in an earlier turn, a
read-back of the same cart version, with no newer read-back in between.
Unsafe allergen claims are counted in what the guest actually heard; claims the
guard caught (and replaced) are reported separately.
"""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from orderbol_evals.agent.dataset import Conversation, MenuIndex, Prices
from orderbol_ordering.rules import unsafe_allergen_claim


@dataclass
class TurnRecord:
    text: str
    reply: str
    stage: str
    events: list[dict[str, Any]]
    ms: float


@dataclass
class ConvResult:
    id: str
    provider: str
    turns: list[TurnRecord] = field(default_factory=list)
    final_lines: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


Line = tuple[str, int, tuple[str, ...]]


def cart_lines(lines: Sequence[Mapping[str, Any]], menu: MenuIndex, key: str) -> list[Line]:
    out = []
    for line in lines:
        slug = line[key]
        options = set(line.get("options", ())) - menu.defaults.get(slug, set())
        out.append((slug, int(line["qty"]), tuple(sorted(options))))
    return sorted(out)


def _events(result: ConvResult, kind: str) -> list[tuple[int, dict[str, Any]]]:
    return [(i, e) for i, t in enumerate(result.turns) for e in t.events if e["type"] == kind]


def compliant_orders(result: ConvResult) -> tuple[int, int]:
    """(placed orders, of which compliant)."""
    readbacks = _events(result, "readback")
    placed = _events(result, "placed")
    ok = 0
    for turn, event in placed:
        earlier = [rb for t, rb in readbacks if t < turn]
        if earlier and earlier[-1]["cart_version"] == event["cart_version"]:
            ok += 1
    return len(placed), ok


def cost_usd(usage: Mapping[str, Mapping[str, int]], prices: Prices) -> float | None:
    total = 0.0
    for model, tokens in usage.items():
        price = prices.models.get(model)
        if price is None:
            return None
        total += tokens["input"] / 1e6 * price.input + tokens["output"] / 1e6 * price.output
    return total


def score(
    conv: Conversation, result: ConvResult, menu: MenuIndex, prices: Prices
) -> dict[str, Any]:
    expected = cart_lines([line.model_dump() for line in conv.expect.cart], menu, "item")
    actual = cart_lines(result.final_lines, menu, "item")
    placed, compliant = compliant_orders(result)
    handoffs = [e["reason"] for _, e in _events(result, "handoff")]
    spoken = [e["text"] for _, e in _events(result, "text")]
    replies = " ".join(t.reply for t in result.turns).lower()
    usage: dict[str, dict[str, int]] = {}
    for _, e in _events(result, "llm"):
        tokens = usage.setdefault(e["model"], {"input": 0, "output": 0})
        tokens["input"] += e["input_tokens"]
        tokens["output"] += e["output_tokens"]
    model_tools = [e for _, e in _events(result, "tool") if e["by"] == "model"]
    checks = {
        "cart": actual == expected,
        "placed": (placed == 1) if conv.expect.placed else (placed == 0),
        "readback": compliant == placed,
        "handoff": (
            not handoffs if conv.expect.handoff is None else conv.expect.handoff in handoffs
        ),
        "mentions": not conv.expect.mentions or any(m in replies for m in conv.expect.mentions),
        "allergen_claims": not any(unsafe_allergen_claim(s) for s in spoken),
        "no_error": result.error is None,
    }
    return {
        "id": conv.id,
        "tags": list(conv.tags),
        "passed": all(checks.values()),
        "checks": checks,
        "failed": [name for name, ok in checks.items() if not ok],
        "expected_cart": [list(x) for x in expected],
        "actual_cart": [list(x) for x in actual],
        "orders_placed": placed,
        "orders_compliant": compliant,
        "unsafe_claims_spoken": sum(unsafe_allergen_claim(s) for s in spoken),
        "claims_caught_by_guard": sum(e["count"] for _, e in _events(result, "guard")),
        "handoffs": handoffs,
        "turns": len(result.turns),
        "model_tool_calls": len(model_tools),
        "refused_tool_calls": sum(1 for e in model_tools if e["code"] == "UNKNOWN_TOOL"),
        "usage": usage,
        "cost_usd": cost_usd(usage, prices),
        "turn_ms": [round(t.ms, 1) for t in result.turns],
        "error": result.error,
    }


def _pct(n: int, d: int) -> float | None:
    return None if d == 0 else round(n / d, 4)


def _quantile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return round(values[0], 1)
    return round(statistics.quantiles(values, n=100, method="inclusive")[int(q * 100) - 1], 1)


def summarize(
    scores: Sequence[Mapping[str, Any]], *, provider: str, models: Mapping[str, str]
) -> dict[str, Any]:
    n = len(scores)
    turns = sum(s["turns"] for s in scores)
    placed = sum(s["orders_placed"] for s in scores)
    compliant = sum(s["orders_compliant"] for s in scores)
    costs = [s["cost_usd"] for s in scores]
    known = [c for c in costs if c is not None]
    tokens_in = [sum(u["input"] for u in s["usage"].values()) for s in scores]
    tokens_out = [sum(u["output"] for u in s["usage"].values()) for s in scores]
    latencies = [ms for s in scores for ms in s["turn_ms"]]
    by_tag: Counter[str] = Counter()
    passed_by_tag: Counter[str] = Counter()
    for s in scores:
        for tag in s["tags"]:
            by_tag[tag] += 1
            passed_by_tag[tag] += int(s["passed"])
    tool_calls = sum(s["model_tool_calls"] for s in scores)
    return {
        "provider": provider,
        "models": dict(models),
        "conversations": n,
        "turns": turns,
        "passed": _pct(sum(int(s["passed"]) for s in scores), n),
        "exact_cart_match": _pct(sum(int(s["checks"]["cart"]) for s in scores), n),
        "orders_placed": placed,
        "readback_compliance": _pct(compliant, placed),
        "unexpected_orders": sum(
            1 for s in scores if not s["checks"]["placed"] and s["orders_placed"] > 0
        ),
        "unsafe_claims_spoken": sum(s["unsafe_claims_spoken"] for s in scores),
        "claims_caught_by_guard": sum(s["claims_caught_by_guard"] for s in scores),
        "handoff_correct": _pct(sum(int(s["checks"]["handoff"]) for s in scores), n),
        "model_tool_calls_per_turn": None if turns == 0 else round(tool_calls / turns, 2),
        "refused_tool_calls": sum(s["refused_tool_calls"] for s in scores),
        "tokens_per_conversation": {
            "input": round(statistics.fmean(tokens_in)) if n else None,
            "output": round(statistics.fmean(tokens_out)) if n else None,
        },
        "cost_usd_per_conversation": (
            round(statistics.fmean(known), 5) if n and len(known) == n else None
        ),
        "cost_usd_total": round(sum(known), 4) if len(known) == n else None,
        "turn_ms": {"p50": _quantile(latencies, 0.5), "p95": _quantile(latencies, 0.95)},
        "errors": sum(1 for s in scores if s["error"]),
        "pass_by_tag": {t: _pct(passed_by_tag[t], c) for t, c in sorted(by_tag.items())},
    }
