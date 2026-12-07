"""Scoring run with scripted engines: real and synthetic stay apart, failures count."""

import datetime as dt
import json
from pathlib import Path

import pytest
from asr_testkit import add_clip, prompts, vocab

from orderbol_evals.asr.config import load_prices
from orderbol_evals.asr.engines.base import Clip
from orderbol_evals.asr.engines.fake import FakeEngine
from orderbol_evals.asr.manifest import Row
from orderbol_evals.asr.paths import ASR_DIR
from orderbol_evals.asr.report import markdown
from orderbol_evals.asr.runner import evaluate, stamp_for, summarize, write_outputs

NOW = dt.datetime(2026, 12, 7, 10, 30, tzinfo=dt.UTC)


@pytest.fixture
def rows(tmp_path: Path) -> list[Row]:
    p = prompts()
    return [
        add_clip(tmp_path, p[0], "real", "S01"),
        add_clip(tmp_path, p[1], "real", "S02"),
        add_clip(tmp_path, p[0], "synthetic", "tts-kavya_hi_conversational"),
    ]


class Clock:
    def __init__(self, step: float) -> None:
        self.t = 0.0
        self.step = step

    def __call__(self) -> float:
        self.t += self.step
        return self.t


def run(rows: list[Row], data_dir: Path) -> tuple[list[FakeEngine], dict[str, object], str]:
    by_utt = {r.utt_id: r for r in rows}
    perfect = FakeEngine("perfect", lambda c: by_utt[c.utt_id].ref_deva)  # other script
    flaky = FakeEngine(
        "flaky",
        {rows[0].utt_id: rows[0].ref_roman, rows[2].utt_id: "kuch nahi"},
        fail={rows[1].utt_id},
    )
    engines = [perfect, flaky]
    results = evaluate(engines, rows, data_dir, vocab(), clock=Clock(0.25))
    summary = summarize(
        results,
        rows,
        engines,
        {"perfect": "local", "flaky": "openai-gpt-transcribe"},
        load_prices(),
        {"manifest": ASR_DIR / "manifest.csv", "prices": ASR_DIR / "prices.yaml"},
        85.0,
        NOW,
    )
    return engines, summary, markdown(summary)


def subset(summary: dict[str, object], engine: str, source: str) -> dict[str, object]:
    engines = summary["engines"]
    assert isinstance(engines, list)
    entry = next(e for e in engines if e["id"] == engine)
    result: dict[str, object] = entry["subsets"][source]
    return result


def test_perfect_engine_in_the_other_script_scores_zero(rows: list[Row], tmp_path: Path) -> None:
    engines, summary, _ = run(rows, tmp_path)
    assert all(e.warmed and e.closed for e in engines)
    for source in ("real", "synthetic"):
        s = subset(summary, "perfect", source)
        assert (s["wer"], s["cer"], s["dish_error_rate"], s["failures"]) == (0.0, 0.0, 0.0, 0)
        assert s["latency_ms"] == {"p50": 250.0, "p95": 250.0, "mean": 250.0}
        assert s["estimated_cost_inr"] is None  # local engine


def test_failures_count_as_empty_transcripts(rows: list[Row], tmp_path: Path) -> None:
    _, summary, _ = run(rows, tmp_path)
    real = subset(summary, "flaky", "real")
    assert real["failures"] == 1
    assert real["utterances"] == 2
    assert real["speakers"] == 2
    words = real["words"]
    assert isinstance(words, dict)
    # the failed clip deletes every reference word of rows[1]
    assert words["deletions"] == len(vocab().normaliser.tokens(rows[1].ref_roman))
    dishes = real["dishes"]
    assert isinstance(dishes, dict)
    assert dishes["missed"] == len(rows[1].dish_ids)
    synthetic = subset(summary, "flaky", "synthetic")
    assert synthetic["dish_error_rate"] == 1.0
    assert synthetic["estimated_cost_inr"] is not None


def test_real_and_synthetic_are_reported_separately(rows: list[Row], tmp_path: Path) -> None:
    _, summary, md = run(rows, tmp_path)
    dataset = summary["dataset"]
    assert isinstance(dataset, dict)
    assert dataset["sources"] == {
        "real": {"utterances": 2, "speakers": 2},
        "synthetic": {"utterances": 1, "speakers": 1},
    }
    real_at = md.index("## Real recordings")
    synth_at = md.index("## Synthetic (TTS) audio")
    assert real_at < synth_at
    real_table = md[real_at:synth_at]
    assert "| perfect | 0.0% | 0.0% | 0.0% (0/" in real_table
    assert "| flaky |" in real_table
    assert "| 1 |" in real_table
    assert "never used alone to pick an engine" in md


def test_only_synthetic_has_no_real_section(rows: list[Row], tmp_path: Path) -> None:
    only = [r for r in rows if r.source == "synthetic"]
    engine = FakeEngine("e", lambda c: "")
    results = evaluate([engine], only, tmp_path, vocab())
    s = summarize(results, only, [engine], {"e": "local"}, load_prices(), {}, 85.0, NOW)
    text = markdown(s)
    assert "Real recordings" not in text
    assert "Synthetic (TTS) audio" in text


def test_outputs_are_written(rows: list[Row], tmp_path: Path) -> None:
    by_utt = {r.utt_id: r for r in rows}
    engine = FakeEngine("e", lambda c: by_utt[c.utt_id].ref_roman)
    results = evaluate([engine], rows, tmp_path, vocab())
    summary = summarize(results, rows, [engine], {"e": "local"}, load_prices(), {}, 85.0, NOW)
    stamp = stamp_for(NOW)
    assert stamp == "20261207T103000Z"
    json_path, md_path, raw_path = write_outputs(
        summary, results, tmp_path / "asr", tmp_path / "raw", stamp, markdown(summary)
    )
    assert json.loads(json_path.read_text(encoding="utf-8"))["suite"] == "asr"
    assert md_path.read_text(encoding="utf-8").startswith("# ASR baseline")
    lines = raw_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert {json.loads(x)["speaker_id"] for x in lines} == {r.speaker_id for r in rows}
    for path in (json_path, md_path, raw_path):
        assert b"\r" not in path.read_bytes()


def test_progress_and_clip_paths(rows: list[Row], tmp_path: Path) -> None:
    seen: list[Clip] = []
    engine = FakeEngine("e", lambda c: "", on_call=seen.append)
    messages: list[str] = []
    evaluate([engine], rows, tmp_path, vocab(), progress=messages.append)
    assert [c.path for c in seen] == [tmp_path / r.path for r in rows]
    assert messages == ["e: 3/3"]
