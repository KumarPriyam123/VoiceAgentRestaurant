"""``scripts/report.sh``: the README's result tables, written from the stored results (I11).

Each table sits between two markers and is replaced as a whole. Everything in it comes
from result files in ``evals/results``: no clock, no network, no order of files on disk.
The same results therefore always give the same bytes, and ``--check`` (run by the tests)
fails when the README says something the results do not.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from orderbol_evals.agent.report import _pct as agent_pct
from orderbol_evals.agent.report import _usd
from orderbol_evals.asr.report import _cost, _ms, _pct
from orderbol_evals.voice.report import NAMES, _rupees

Run = Mapping[str, Any]


class ReportError(RuntimeError):
    pass


def load_runs(results: Path, suite: str) -> list[tuple[str, Run]]:
    """The suite's result files, oldest first."""
    runs = []
    for path in sorted((results / suite).glob("*.json")):
        runs.append((path.name, json.loads(path.read_text(encoding="utf-8"))))
    return sorted(runs, key=lambda r: (r[1]["created_at"], r[0]))


def _day(run: Run) -> str:
    return str(run["created_at"])[:10]


def _days(runs: list[Run]) -> str:
    first, last = min(map(_day, runs)), max(map(_day, runs))
    return first if first == last else f"{first} to {last}"


def _files(suite: str, names: list[str]) -> str:
    links = [f"[{n.removesuffix('.json')}](evals/results/{suite}/{n})" for n in sorted(set(names))]
    return "Results: " + ", ".join(links) + "."


def _asr_dataset(run: Run) -> tuple[str, int]:
    return run["dataset"]["files"]["manifest"]["sha256"], run["normaliser_version"]


def asr(results: Path) -> str:
    # Clips changed to sound like phone calls (P15) are another test: never in this table.
    runs = [r for r in load_runs(results, "asr") if "audio" not in r[1]["dataset"]]
    if not runs:
        return "_Not run yet._"
    # Engines are run a few at a time. Those measured on the newest run's clips and
    # scored the same way belong in one table; each engine's newest run counts.
    dataset = _asr_dataset(runs[-1][1])
    engines: dict[str, tuple[str, Run, Run]] = {}
    for name, run in runs:
        if _asr_dataset(run) == dataset:
            engines.update({e["id"]: (name, run, e) for e in run["engines"]})
    out: list[str] = []
    for source, title in (
        ("real", "Real recordings"),
        ("synthetic", "Synthetic (text-to-speech) audio: easier than real guests, not a claim"),
    ):
        rows = [
            (name, run, e, e["subsets"][source])
            for name, run, e in engines.values()
            if source in e["subsets"]
        ]
        if not rows:
            continue
        rows.sort(key=lambda r: (r[3]["dish_error_rate"], r[3]["wer"], r[2]["id"]))
        info = rows[0][1]["dataset"]["sources"][source]
        out += [
            f"**{title}** ({info['utterances']} utterances, {info['speakers']} voices)",
            "",
            "| Engine | Dish-name error | WER | p50 / p95 latency | Cost per minute |",
            "|---|---:|---:|---:|---:|",
        ]
        for _, _, engine, s in rows:
            out.append(
                f"| {engine['id']} | {_pct(s['dish_error_rate'])} | {_pct(s['wer'])} "
                f"| {_ms(s['latency_ms'], 'p50')} / {_ms(s['latency_ms'], 'p95')} "
                f"| {_cost(engine['price'])} |"
            )
        out += [
            "",
            f"Dataset: `evals/asr/manifest.csv` sha256 `{dataset[0][:12]}`, normaliser "
            f"v{dataset[1]}. Run {_days([r[1] for r in rows])}. "
            + _files("asr", [r[0] for r in rows]),
            "",
        ]
    if not any(line.startswith("**Real") for line in out):
        out += ["No real recordings yet: they need consenting speakers.", ""]
    return "\n".join([*out, *_asr_by_phone(results, dataset, engines)]).rstrip()


def _asr_by_phone(
    results: Path, dataset: tuple[str, int], browser: Mapping[str, tuple[str, Run, Run]]
) -> list[str]:
    """How much the same clips lose over a phone line (P15): engines scored both ways."""
    phone: dict[str, tuple[str, Run, Run]] = {}
    for name, run in load_runs(results, "asr"):
        if "audio" in run["dataset"] and _asr_dataset(run) == dataset:
            phone.update({e["id"]: (name, run, e) for e in run["engines"]})
    out: list[str] = []
    for source, title in (("real", "Real recordings"), ("synthetic", "Synthetic audio")):
        rows = []
        for engine_id, (name, run, engine) in sorted(phone.items()):
            near = browser[engine_id][2]["subsets"].get(source) if engine_id in browser else None
            far = engine["subsets"].get(source)
            if near and far and near["utterances"] == far["utterances"]:
                rows.append((engine_id, name, run, near, far))
        if not rows:
            continue
        out += [
            f"**{title}, the same clips over a phone line** ({rows[0][2]['dataset']['audio']})",
            "",
            "| Engine | Dish-name error: browser / phone | WER: browser / phone |",
            "|---|---:|---:|",
        ]
        for engine_id, _, _, near, far in rows:
            out.append(
                f"| {engine_id} "
                f"| {_pct(near['dish_error_rate'])} / {_pct(far['dish_error_rate'])} "
                f"| {_pct(near['wer'])} / {_pct(far['wer'])} |"
            )
        out += [
            "",
            f"Run {_days([r[2] for r in rows])}. " + _files("asr", [r[1] for r in rows]),
            "",
        ]
    return out


def menu_search(results: Path) -> str:
    runs = load_runs(results, "menu_search")
    if not runs:
        return "_Not run yet._"
    name, run = runs[-1]
    data = run["dataset"]
    resolved = {r["config"]: r for r in run["resolve"]}
    out = [
        "| Search | recall@5 | MRR | Filter violations | Misheard names: usable / wrong "
        "| p50 / p95 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for s in run["search"]:
        r = resolved.get(s["config"])
        misheard = "n/a" if r is None else f"{_pct(r['usable'])} / {_pct(r['wrong_match_rate'])}"
        out.append(
            f"| {s['config']} | {s['recall_at_5']:.3f} | {s['mrr']:.3f} | {s['violations']} "
            f"| {misheard} | {_ms(s['latency_ms'], 'p50')} / {_ms(s['latency_ms'], 'p95')} |"
        )
    files = ", ".join(
        f"`{f['path']}` sha256 `{f['sha256'][:12]}`" for f in _dataset_files(data["files"])
    )
    out += [
        "",
        f"Dataset: {files}; {data['queries']} written queries, {data['resolve_items']} misheard "
        f"dish names ({data['resolve_audio']}). Run {_day(run)}. " + _files("menu_search", [name]),
    ]
    return "\n".join(out)


def _dataset_files(files: Mapping[str, Mapping[str, str]]) -> list[Mapping[str, str]]:
    return sorted(files.values(), key=lambda f: f["path"])


def _stamp(run: Run) -> str:
    data = run["dataset"]
    return f"`{data['path']}` v{data['version']} sha256 `{data['sha256'][:12]}`"


def agent(results: Path) -> str:
    runs = load_runs(results, "agent")
    if not runs:
        return "_Not run yet: it needs a paid language-model key (`scripts/eval.sh agent`)._"
    name, run = runs[-1]
    out = [
        "| Models (large / small) | Exact cart | Read-back before every order "
        "| Unsafe allergy claims | Turn p50 / p95 | Cost per conversation |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for s in run["summaries"]:
        turn, models = s["turn_ms"], s["models"]
        out.append(
            f"| {models['large']} / {models['small']} | {agent_pct(s['exact_cart_match'])} "
            f"| {agent_pct(s['readback_compliance'])} of {s['orders_placed']} "
            f"| {s['unsafe_claims_spoken']} | {_ms(turn, 'p50')} / {_ms(turn, 'p95')} "
            f"| {_usd(s['cost_usd_per_conversation'])} |"
        )
    out += [
        "",
        f"Dataset: {_stamp(run)}, {run['dataset']['conversations']} scripted text conversations. "
        f"Prices of {run['prices_checked']}. Run {_day(run)}. " + _files("agent", [name]),
    ]
    return "\n".join(out)


def voice(results: Path) -> str:
    runs = load_runs(results, "voice")
    if not runs:
        return (
            "_Not run yet: it needs the ten scripted calls, spoken by a person to each "
            "pipeline (`scripts/eval.sh voice`). Pipeline C was not built._"
        )
    name, run = runs[-1]
    out = [
        "| Pipeline | Calls | Cart match | Interruptions handled | Voice to voice p50 / p95 |",
        "|---|---:|---:|---:|---:|",
    ]
    for s in run["summaries"]:
        out.append(
            f"| {NAMES[s['pipeline']]} | {s['calls']} | {s['cart_match']}/{s['calls']} "
            f"| {s['interruptions_handled']}/{s['interruptions']} "
            f"| {_ms(_known(s['latency_ms']), 'p50')} / {_ms(_known(s['latency_ms']), 'p95')} |"
        )
    out += [
        "",
        f"Dataset: {_stamp(run)}. Setup: {run['setup']}. Run {_day(run)}. "
        "Pipeline C was not built. " + _files("voice", [name]),
    ]
    return "\n".join(out)


def _known(latency: Run) -> Run | None:
    return latency if latency["n"] else None


def cost(results: Path) -> str:
    runs = load_runs(results, "voice")
    if not runs:
        return (
            "_Not measured yet: it comes from the same ten calls per pipeline. Every call "
            "already stores what it used and its estimated cost, shown in the owner's call log._"
        )
    name, run = runs[-1]
    out = ["| Pipeline | Calls | Mean cost per call |", "|---|---:|---:|"]
    for s in run["summaries"]:
        out.append(f"| {NAMES[s['pipeline']]} | {s['calls']} | {_rupees(s['mean_cost_paise'])} |")
    prices = ", ".join(run.get("prices_as_of") or []) or "an unknown date"
    out += [
        "",
        f"Estimates from list prices of {prices}, without GST. Dataset: {_stamp(run)}. "
        f"Run {_day(run)}. " + _files("voice", [name]),
    ]
    return "\n".join(out)


TABLES: Mapping[str, Callable[[Path], str]] = {
    "asr": asr,
    "menu_search": menu_search,
    "agent": agent,
    "voice": voice,
    "cost": cost,
}


def _markers(name: str) -> tuple[str, str]:
    return f"<!-- report:{name}:start -->", f"<!-- report:{name}:end -->"


def render(readme: str, results: Path) -> str:
    """The README with every table regenerated; the text around them is left alone."""
    for name, table in TABLES.items():
        start, end = _markers(name)
        if readme.count(start) != 1 or readme.count(end) != 1:
            raise ReportError(f"the README needs exactly one pair of {name!r} markers")
        before, _, rest = readme.partition(start)
        _, found, after = rest.partition(end)
        if not found:
            raise ReportError(f"the {name!r} markers are in the wrong order")
        readme = f"{before}{start}\n{table(results)}\n{end}{after}"
    return readme


def write(readme: Path, results: Path, *, check: bool = False) -> bool:
    """True if the README was already up to date. ``check`` changes nothing."""
    before = readme.read_text(encoding="utf-8")
    after = render(before, results)
    if after != before and not check:
        readme.write_bytes(after.encode())
    return after == before
