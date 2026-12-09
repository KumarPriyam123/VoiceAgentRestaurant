"""Markdown tables for a menu search summary."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from orderbol_evals.menu_search.dataset import KINDS
from orderbol_evals.menu_search.metrics import OUTCOMES


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def _num(value: float | None, digits: int = 3) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f} ms"


def markdown(summary: Mapping[str, Any]) -> str:
    ds = summary["dataset"]
    lines = [
        f"# Menu search ({summary['created_at']})",
        "",
        f"{ds['queries']} labelled queries; sold out during the run: "
        f"{', '.join(ds['unavailable']) or 'none'}. "
        f"recall@{summary['k']} = |relevant ∩ top {summary['k']}| / "
        f"min(|relevant|, {summary['k']}); MRR over the top {summary['k']}.",
        f"Latency: ranking only (query vectors computed beforehand), local Postgres "
        f"on {summary['machine']['os']} with {summary['machine']['cpus']} CPUs.",
        "",
        "## Search",
        "",
        "| Configuration | recall@5 | MRR | Filter violations | p50 | p95 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for c in summary["search"]:
        lines.append(
            f"| {c['config']} | {_pct(c['recall_at_5'])} | {_num(c['mrr'])} "
            f"| {c['violations']} | {_ms(c['latency_ms']['p50'])} | {_ms(c['latency_ms']['p95'])} |"
        )
    kinds = [k for k in KINDS if any(k in c["by_kind"] for c in summary["search"])]
    lines += [
        "",
        "recall@5 by query kind:",
        "",
        "| Configuration | " + " | ".join(kinds) + " |",
        "|---|" + "---:|" * len(kinds),
    ]
    for c in summary["search"]:
        cells = []
        for k in kinds:
            sub = c["by_kind"].get(k)
            if sub is None:
                cells.append("-")
            elif sub["recall_at_5"] is None:
                cells.append(f"n={sub['queries']}, filters only")
            else:
                cells.append(f"{_pct(sub['recall_at_5'])} (n={sub['queries']})")
        lines.append(f"| {c['config']} | " + " | ".join(cells) + " |")

    lines += [
        "",
        "## Resolve (transcript fragment → dish)",
        "",
        f"{ds['resolve_items']} fragments, {ds['resolve_label']} ({ds['resolve_audio']}).",
        "A wrong match is a confident answer naming another dish; ambiguous and no-match "
        "make the agent ask.",
        "",
        "| Configuration | Top-1 | Usable | "
        + " | ".join(o.replace("_", " ") for o in OUTCOMES)
        + " |",
        "|---|---:|---:|" + "---:|" * len(OUTCOMES),
    ]
    for c in summary["resolve"]:
        lines.append(
            f"| {c['config']} | {_pct(c['top1'])} | {_pct(c['usable'])} | "
            + " | ".join(str(c["outcomes"][o]) for o in OUTCOMES)
            + " |"
        )
    lines += [
        "",
        "Usable = matched correctly, or ambiguous with the right dish among the choices. "
        "Fragments the P02 dish matcher missed: "
        + "; ".join(
            f"{c['config']} {_pct(c['missed_in_p02']['usable'])} usable "
            f"(n={c['missed_in_p02']['items']})"
            for c in summary["resolve"]
        )
        + ".",
    ]
    if summary["embeddings"]:
        lines += ["", "## Embeddings", "", "| Key | Model | Documents | Query p50 | Query p95 |"]
        lines.append("|---|---|---:|---:|---:|")
        for key, e in summary["embeddings"].items():
            lines.append(
                f"| {key} | {e['model_id']} | {e['documents']} | {_ms(e['query_p50_ms'])} "
                f"| {_ms(e['query_p95_ms'])} |"
            )
    if summary["violations"]:
        lines += ["", "## Violations", ""]
        for c in summary["search"]:
            lines += [f"- {c['config']}: {v}" for v in c["violation_details"]]
    return "\n".join(lines) + "\n"
