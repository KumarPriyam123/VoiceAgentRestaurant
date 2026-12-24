"""Scoring run with scripted engines: real and synthetic stay apart, failures count."""

import datetime as dt
import json
from pathlib import Path

import httpx2
import pytest
from asr_testkit import add_clip, prompts, vocab
from pydantic import SecretStr

from orderbol_evals.asr.audio import wav_info
from orderbol_evals.asr.config import OpenAIConfig, SarvamConfig, load_engines, load_prices
from orderbol_evals.asr.engines.base import CallStats, Clip, RetryPolicy
from orderbol_evals.asr.engines.fake import FakeEngine
from orderbol_evals.asr.engines.remote import OpenAIEngine, SarvamEngine
from orderbol_evals.asr.manifest import Row
from orderbol_evals.asr.paths import ASR_DIR
from orderbol_evals.asr.report import markdown
from orderbol_evals.asr.runner import (
    Checkpoint,
    evaluate,
    phone_clips,
    run_key,
    stamp_for,
    summarize,
    write_outputs,
)
from orderbol_evals.asr.speakers import plan_deletion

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


class PacedFake(FakeEngine):
    """A rate-limited engine whose waits move the clock."""

    def __init__(self, clock: Clock) -> None:
        super().__init__("paced", lambda c: "x")
        self.clock = clock
        self.waits = 0

    def wait_turn(self) -> None:
        self.waits += 1
        self.clock.t += 3.0  # three seconds of rate-limit waiting


def test_rate_limit_waits_are_not_latency(rows: list[Row], tmp_path: Path) -> None:
    clock = Clock(0.25)
    engine = PacedFake(clock)
    results = evaluate([engine], rows, tmp_path, vocab(), clock=clock)
    assert engine.waits == len(rows)
    assert {r.latency_ms for r in results} == {250.0}


class RetryingFake(FakeEngine):
    """A provider engine that hit a 429 on every clip: 3 s of waiting, 0.3 s answer."""

    def __init__(self, clock: Clock) -> None:
        super().__init__("retrying", lambda c: "x")
        self.clock = clock
        self.last_call: CallStats | None = None

    def transcribe(self, clip: Clip) -> str:
        self.clock.t += 3.3
        self.last_call = CallStats(attempts=2, request_ms=300.0)
        return super().transcribe(clip)


def test_retry_waits_are_not_latency(rows: list[Row], tmp_path: Path) -> None:
    """Failure mode: a provider rate limit inflating latency tenfold (Groq, 2026-12-08)."""
    clock = Clock(0.25)
    engine = RetryingFake(clock)
    results = evaluate([engine], rows, tmp_path, vocab(), clock=clock)
    assert {r.latency_ms for r in results} == {300.0}
    assert {r.retries for r in results} == {1}
    summary = summarize(
        results,
        rows,
        [engine],
        {"retrying": "groq-whisper-large-v3"},
        load_prices(),
        {"manifest": ASR_DIR / "manifest.csv"},
        85.0,
        NOW,
    )
    assert subset(summary, "retrying", "real")["retries"] == 2
    assert "| 0 | 2 |" in markdown(summary)  # Failures, Retries


@pytest.mark.parametrize("provider", ["openai", "sarvam"])
@pytest.mark.parametrize("bad_body", [b"<html>", b"[]", b"{}"])
def test_failed_clips_keep_their_own_retries_and_allow_the_next_clip(
    rows: list[Row], tmp_path: Path, provider: str, bad_body: bytes
) -> None:
    replies = iter(
        [
            httpx2.Response(429),
            httpx2.Response(200, content=bad_body),
            httpx2.Response(503),
            httpx2.Response(503),
            httpx2.Response(503),
            httpx2.Response(200, json={"text": "ek chai", "transcript": "ek chai"}),
        ]
    )
    transport = httpx2.MockTransport(lambda request: next(replies))
    retry = RetryPolicy(attempts=3, sleep=lambda _: None)
    configs = load_engines().engines
    key = SecretStr("offline-test")
    engine: OpenAIEngine | SarvamEngine
    if provider == "openai":
        oa = next(c for c in configs if isinstance(c, OpenAIConfig))
        engine = OpenAIEngine(oa, key, transport=transport, retry=retry)
    else:
        sa = next(c for c in configs if isinstance(c, SarvamConfig))
        engine = SarvamEngine(sa, key, transport=transport, retry=retry)
    malformed, exhausted, ok = evaluate([engine], rows, tmp_path, vocab())
    assert malformed.error
    assert exhausted.error
    assert malformed.latency_ms is None
    assert exhausted.latency_ms is None
    assert (malformed.retries, exhausted.retries, ok.retries) == (1, 2, 0)
    assert ok.hypothesis == "ek chai"
    assert ok.error is None


def test_engines_without_retry_stats_use_the_runner_clock(rows: list[Row], tmp_path: Path) -> None:
    engine = FakeEngine("local", lambda c: "x")
    results = evaluate([engine], rows, tmp_path, vocab(), clock=Clock(0.25))
    assert {(r.latency_ms, r.retries) for r in results} == {(250.0, 0)}


def test_cost_applies_the_minimum_billed_duration(rows: list[Row], tmp_path: Path) -> None:
    prices = load_prices()
    groq = prices.prices["groq-whisper-large-v3"]
    assert groq.min_billed_seconds == 10
    engine = FakeEngine("groq-fake", lambda c: "x")
    results = evaluate([engine], rows, tmp_path, vocab(), clock=Clock(0.25))
    summary = summarize(
        results,
        rows,
        [engine],
        {"groq-fake": "groq-whisper-large-v3"},
        prices,
        {"manifest": ASR_DIR / "manifest.csv"},
        85.0,
        NOW,
    )
    real = subset(summary, "groq-fake", "real")
    inr = groq.per_minute_inr(prices.fx.usd_inr)
    assert inr is not None
    # both real clips are shorter than 10 s, so each bills as 10 s
    assert all(r.duration_ms < 10_000 for r in rows)
    assert real["estimated_cost_inr"] == round(2 * 10 / 60 * inr, 2)


# ---------- interrupted runs ----------


def test_an_interrupted_run_resumes_where_it_stopped(rows: list[Row], tmp_path: Path) -> None:
    by_utt = {r.utt_id: r for r in rows}
    checkpoint = Checkpoint.for_run(tmp_path / "raw", "k")
    calls: list[str] = []

    def power_cut_on_third(clip: Clip) -> None:
        calls.append(clip.utt_id)
        if len(calls) == 3:
            raise KeyboardInterrupt

    first = FakeEngine("e", lambda c: by_utt[c.utt_id].ref_roman, on_call=power_cut_on_third)
    with pytest.raises(KeyboardInterrupt):
        evaluate([first], rows, tmp_path, vocab(), clock=Clock(0.25), on_result=checkpoint.append)
    done = checkpoint.load()
    assert set(done) == {("e", rows[0].utt_id), ("e", rows[1].utt_id)}

    again: list[str] = []
    second = FakeEngine(
        "e", lambda c: by_utt[c.utt_id].ref_roman, on_call=lambda c: again.append(c.utt_id)
    )
    resumed = evaluate(
        [second], rows, tmp_path, vocab(), clock=Clock(0.25), done=done, on_result=checkpoint.append
    )
    assert again == [rows[2].utt_id]  # only the clip that never finished is transcribed
    assert second.warmed
    assert second.closed
    uninterrupted = evaluate(
        [FakeEngine("e", lambda c: by_utt[c.utt_id].ref_roman)],
        rows,
        tmp_path,
        vocab(),
        clock=Clock(0.25),
    )
    assert resumed == uninterrupted
    assert len(checkpoint.load()) == 3


def test_a_finished_engine_is_not_loaded_again(rows: list[Row], tmp_path: Path) -> None:
    checkpoint = Checkpoint(tmp_path / "cp.jsonl")
    evaluate([FakeEngine("e", {})], rows, tmp_path, vocab(), on_result=checkpoint.append)
    engine = FakeEngine("e", {})
    evaluate([engine], rows, tmp_path, vocab(), done=checkpoint.load())
    assert not engine.warmed
    assert engine.closed


def test_a_line_cut_short_by_a_crash_is_dropped(rows: list[Row], tmp_path: Path) -> None:
    checkpoint = Checkpoint(tmp_path / "cp.jsonl")
    evaluate([FakeEngine("e", {})], rows[:1], tmp_path, vocab(), on_result=checkpoint.append)
    checkpoint.path.write_bytes(checkpoint.path.read_bytes() + b'{"engine": "e", "utt_')
    assert set(checkpoint.load()) == {("e", rows[0].utt_id)}
    # the torn tail is gone, so the next append starts on a line of its own
    evaluate([FakeEngine("e", {})], rows[1:2], tmp_path, vocab(), on_result=checkpoint.append)
    assert set(checkpoint.load()) == {("e", rows[0].utt_id), ("e", rows[1].utt_id)}


def test_results_carry_over_only_within_the_same_run(rows: list[Row]) -> None:
    class Configured(FakeEngine):
        def __init__(self, beam: int, load_seconds: float) -> None:
            super().__init__("e", {})
            self.beam, self.load_seconds = beam, load_seconds

        def describe(self) -> dict[str, object]:
            return {"beam_size": self.beam, "load_seconds": self.load_seconds}

    files = {"manifest": ASR_DIR / "manifest.csv"}
    key = run_key([Configured(5, 1.0)], rows, files, 85.0)
    assert run_key([Configured(5, 9.0)], rows, files, 85.0) == key  # load time is not a setting
    assert run_key([Configured(1, 1.0)], rows, files, 85.0) != key
    assert run_key([Configured(5, 1.0)], rows[:2], files, 85.0) != key
    assert run_key([Configured(5, 1.0)], rows, files, 90.0) != key
    assert run_key([Configured(5, 1.0)], rows, files, 85.0, phone=True) != key
    assert run_key([Configured(5, 1.0)], rows, {"prices": ASR_DIR / "prices.yaml"}, 85.0) != key


def test_clips_can_be_heard_as_over_a_phone_line(rows: list[Row], tmp_path: Path) -> None:
    folder = tmp_path / "phone"
    phone_clips(rows, tmp_path, folder)
    for row in rows:
        before, after = (tmp_path / row.path).read_bytes(), (folder / row.path).read_bytes()
        assert wav_info(after) == wav_info(before)  # same rate and length: same reference
        assert after != before


def test_speaker_deletion_covers_checkpoint_files(rows: list[Row], tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    checkpoint = Checkpoint.for_run(raw, "k")
    evaluate([FakeEngine("e", {})], rows, tmp_path, vocab(), on_result=checkpoint.append)
    plan = plan_deletion("S01", tmp_path, list(rows), raw, tmp_path / "TEST_SPEAKERS.txt")
    assert plan.raw_files == [checkpoint.path]
    assert plan.raw_result_lines == 1
