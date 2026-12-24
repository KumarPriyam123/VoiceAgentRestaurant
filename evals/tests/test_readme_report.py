"""``scripts/report.sh``: same results, same README; and the README says nothing else (I11)."""

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from orderbol_evals import cli, readme
from orderbol_evals.asr.paths import REPO_ROOT

RESULTS = REPO_ROOT / "evals" / "results"
DATASET = {"path": "evals/x.yaml", "version": 2, "sha256": "ab" * 32, "conversations": 40}
AGENT: dict[str, Any] = {
    "suite": "agent",
    "created_at": "2027-01-02T10:00:00+00:00",
    "dataset": DATASET,
    "prices_checked": "2026-12-16",
    "summaries": [
        {
            "models": {"large": "big", "small": "little"},
            "exact_cart_match": 0.925,
            "readback_compliance": 1.0,
            "orders_placed": 21,
            "unsafe_claims_spoken": 0,
            "turn_ms": {"p50": 900.0, "p95": 2100.0},
            "cost_usd_per_conversation": 0.0123,
        }
    ],
}
VOICE: dict[str, Any] = {
    "suite": "voice",
    "created_at": "2027-01-03T10:00:00+00:00",
    "dataset": DATASET,
    "setup": "one speaker, quiet room",
    "prices_as_of": ["2026-12-16"],
    "summaries": [
        {
            "pipeline": "A",
            "calls": 10,
            "cart_match": 9,
            "interruptions": 2,
            "interruptions_handled": 2,
            "latency_ms": {"n": 40, "p50": 1400.0, "p95": 2600.0},
            "mean_cost_paise": 412.5,
        },
        {
            "pipeline": "B",
            "calls": 10,
            "cart_match": 8,
            "interruptions": 2,
            "interruptions_handled": 1,
            "latency_ms": {"n": 0, "p50": None, "p95": None},
            "mean_cost_paise": None,
        },
    ],
}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shutil.copy(REPO_ROOT / "README.md", tmp_path / "README.md")
    shutil.copytree(RESULTS, tmp_path / "evals" / "results")
    return tmp_path


def _add(root: Path, suite: str, name: str, run: dict[str, Any]) -> None:
    folder = root / "evals" / "results" / suite
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(run), encoding="utf-8")


def test_the_committed_readme_matches_the_committed_results() -> None:
    assert cli.report(check=True) == 0


def test_a_second_run_changes_nothing(root: Path) -> None:
    _add(root, "agent", "20270102T100000Z.json", AGENT)
    _add(root, "voice", "20270103T100000Z.json", VOICE)
    assert cli.report(check=True, root=root) == 1  # new results: out of date
    assert cli.report(check=False, root=root) == 0
    once = (root / "README.md").read_bytes()
    assert cli.report(check=False, root=root) == 0
    assert (root / "README.md").read_bytes() == once
    assert b"\r" not in once


def test_tables_show_the_results_and_where_they_came_from(root: Path) -> None:
    _add(root, "agent", "20270102T100000Z.json", AGENT)
    _add(root, "voice", "20270103T100000Z.json", VOICE)
    results = root / "evals" / "results"
    agent = readme.agent(results)
    assert "| big / little | 92.5% | 100.0% of 21 | 0 | 900 ms / 2,100 ms | $0.0123 |" in agent
    assert "v2 sha256 `abababababab`" in agent
    assert "Run 2027-01-02" in agent
    voice = readme.voice(results)
    assert "| 10 | 9/10 | 2/2 | 1,400 ms / 2,600 ms |" in voice
    assert "| 10 | 8/10 | 1/2 | n/a / n/a |" in voice
    cost = readme.cost(results)
    assert "₹4.12" in cost
    assert "| 10 | n/a |" in cost  # a price was missing: no mean is made up
    assert "2026-12-16" in cost


def test_real_and_synthetic_audio_never_share_a_table(root: Path) -> None:
    results = root / "evals" / "results"
    before = readme.asr(results)
    assert "Real recordings" not in before
    assert "No real recordings yet" in before

    name = max(p.name for p in (results / "asr").glob("*.json"))
    run = json.loads((results / "asr" / name).read_text(encoding="utf-8"))
    run["created_at"] = "2027-01-04T10:00:00+00:00"
    run["dataset"]["sources"]["real"] = {"utterances": 60, "speakers": 2}
    [engine] = run["engines"]
    engine["subsets"]["real"] = copy.deepcopy(engine["subsets"]["synthetic"])
    engine["subsets"]["real"]["wer"] = 0.4321
    _add(root, "asr", "20270104T100000Z.json", run)
    real, synthetic = readme.asr(results).split("**Synthetic")
    assert "43.2%" in real
    assert "43.2%" not in synthetic


def test_phone_audio_has_a_table_of_its_own(root: Path) -> None:
    """P15: a phone run must not replace an engine's ordinary result, only stand beside it."""
    results = root / "evals" / "results"
    before = readme.asr(results)
    name = max(p.name for p in (results / "asr").glob("*.json"))
    run = json.loads((results / "asr" / name).read_text(encoding="utf-8"))
    run["created_at"] = "2027-01-04T10:00:00+00:00"
    run["dataset"]["audio"] = "phone line"
    [engine] = run["engines"]
    was = engine["subsets"]["synthetic"]["wer"]
    engine["subsets"]["synthetic"]["wer"] = 0.4321
    _add(root, "asr", "20270104T100000Z.json", run)
    after = readme.asr(results)
    assert after.startswith(before)
    added = after[len(before) :].splitlines()
    [row] = [line for line in added if line.startswith("| ") and "%" in line]
    assert row.startswith(f"| {engine['id']} |")
    assert row.endswith(f"| {100 * was:.1f}% / 43.2% |")

    engine["subsets"]["synthetic"]["utterances"] = 5  # a smoke run on a few clips
    run["created_at"] = "2027-01-05T10:00:00+00:00"
    _add(root, "asr", "20270105T100000Z.json", run)
    assert readme.asr(results) == before


def test_other_clips_or_another_scorer_are_another_table(root: Path) -> None:
    results = root / "evals" / "results"
    name = max(p.name for p in (results / "asr").glob("*.json"))
    run = json.loads((results / "asr" / name).read_text(encoding="utf-8"))
    run["created_at"] = "2027-01-04T10:00:00+00:00"
    run["normaliser_version"] = "next"
    _add(root, "asr", "20270104T100000Z.json", run)
    table = readme.asr(results)
    assert run["engines"][0]["id"] in table
    assert "elevenlabs" not in table  # scored by the old rules: not comparable


def test_missing_markers_stop_the_report(root: Path) -> None:
    path = root / "README.md"
    path.write_text(path.read_text(encoding="utf-8").replace("report:cost:end", "x"), "utf-8")
    before = path.read_bytes()
    assert cli.report(check=False, root=root) == 1
    assert path.read_bytes() == before
