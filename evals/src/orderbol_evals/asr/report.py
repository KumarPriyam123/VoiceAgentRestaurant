"""Markdown tables from an ASR results summary (real and synthetic never mixed)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

TITLES = {
    "real": "Real recordings",
    "synthetic": "Synthetic (TTS) audio: not real speech, never used alone to pick an engine",
}


def _pct(value: object) -> str:
    return f"{100 * float(str(value)):.1f}%"


def _ms(latency: Mapping[str, Any] | None, key: str) -> str:
    return "n/a" if not latency else f"{float(latency[key]):,.0f} ms"


def _cost(price: Mapping[str, Any]) -> str:
    label = str(price["label"])
    inr = price.get("inr_per_minute")
    if inr is None:
        return label
    return label if label.startswith("₹") else f"{label} (≈₹{float(inr):.2f})"


def markdown(summary: Mapping[str, Any]) -> str:
    dataset = summary["dataset"]
    dm = summary["dish_match"]
    prices = summary["prices"]
    lines = [
        f"# ASR baseline ({summary['created_at']})",
        "",
        f"Normaliser v{summary['normaliser_version']}; dish match threshold {dm['threshold']:g} "
        f"({dm['method']}). Latency: {summary['latency']}.",
        f"Prices checked {prices['checked_on']}; ₹ = $ x {prices['usd_inr']} "
        f"(RBI reference rate, {prices['fx_date']}).",
        "",
    ]
    if "audio" in dataset:
        lines += [f"**Every clip was changed before it was scored: {dataset['audio']}.**", ""]
    for source, title in TITLES.items():
        info = dataset["sources"].get(source)
        if not info:
            continue
        rows = [(e, e["subsets"].get(source)) for e in summary["engines"]]
        rows = [(e, s) for e, s in rows if s]
        if not rows:
            continue
        minutes = rows[0][1]["audio_minutes"]
        lines += [
            f"## {title}",
            "",
            f"{info['utterances']} utterances, {info['speakers']} speakers, "
            f"{minutes:g} min of audio.",
            "",
            "| Engine | WER | CER | Dish-name error | p50 latency | p95 latency "
            "| Cost/min | Failures | Retries |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for engine, s in rows:
            lines.append(
                f"| {engine['id']} | {_pct(s['wer'])} | {_pct(s['cer'])} | "
                f"{_pct(s['dish_error_rate'])} "
                f"({s['dishes']['missed']}/{s['dishes']['expected']}) | "
                f"{_ms(s['latency_ms'], 'p50')} | {_ms(s['latency_ms'], 'p95')} | "
                f"{_cost(engine['price'])} | {s['failures']} | {s.get('retries', 'n/a')} |"
            )
        lines.append("")
    resumed = summary.get("resumed_clips") or 0
    if resumed:
        lines.append(
            f"{resumed} clip result(s) carried over from an interrupted attempt of this run "
            "(same engines, clips, data files and scorer)."
        )
    git = summary.get("git") or {}
    if git.get("commit"):
        lines.append(
            f"Code: `{str(git['commit'])[:12]}`"
            f"{' (uncommitted changes)' if git.get('dirty') else ''}."
        )
    files = dataset.get("files", {})
    if "manifest" in files:
        lines.append(f"Manifest sha256 `{files['manifest']['sha256'][:12]}`.")
    return "\n".join(lines).rstrip() + "\n"
