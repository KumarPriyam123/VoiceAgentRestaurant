"""Run engines over the manifest and score them (``scripts/eval.sh asr``).

Output, named by a UTC timestamp:

- ``evals/results/asr/<stamp>.json``: aggregate metrics per engine and per
  source; real and synthetic audio are scored and reported separately (I11).
- ``evals/results/asr/<stamp>.md``: the same as markdown tables.
- ``evals/results/raw/asr/<stamp>.jsonl`` (gitignored): one line per engine and
  clip with the raw and normalised transcript, for error analysis.

A failed transcription counts as an empty transcript (every word deleted, every
dish missed) and is reported in the ``failures`` column; it never disappears.
Provider retries are counted in the ``retries`` column and left out of latency.

While a run is going, each clip's result is appended to
``evals/results/raw/asr/checkpoints/<run key>.jsonl`` as soon as it is scored. If
the run is interrupted (crash, reboot), the same command resumes from that file
instead of starting over; the file is deleted once the results are written.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import platform
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from orderbol_evals.asr.audio import (
    AudioFormatError,
    pcm_frames,
    require_dataset_format,
    sha256_bytes,
    wav_bytes,
    write_atomic,
)
from orderbol_evals.asr.config import Price, PricesFile
from orderbol_evals.asr.dishes import (
    DEFAULT_THRESHOLD,
    METHOD,
    SHORT_FORM,
    SPLIT_THRESHOLD,
    DishMatcher,
    DishOutcome,
    dish_outcome,
)
from orderbol_evals.asr.engines.base import Clip, EngineError, Paced, Retrying, SttEngine
from orderbol_evals.asr.manifest import SOURCES, Row
from orderbol_evals.asr.metrics import char_edits, dish_counts, percentile, word_edits
from orderbol_evals.asr.paths import REPO_ROOT
from orderbol_evals.asr.text import NORMALISER_VERSION
from orderbol_evals.asr.vocab import Vocabulary
from orderbol_voice.phone_audio import phone_pcm16


@dataclass(frozen=True)
class UttResult:
    engine: str
    utt_id: str
    source: str
    speaker_id: str
    prompt_id: str
    duration_ms: int
    hypothesis: str
    hypothesis_norm: str
    reference_norm: str
    latency_ms: float | None
    retries: int
    error: str | None
    dishes_expected: tuple[str, ...]
    dishes_found: tuple[str, ...]
    dishes_missed: tuple[str, ...]


ResultKey = tuple[str, str]  # (engine id, utt_id)
PHONE_AUDIO = "phone line: 300 to 3400 Hz, 8 kHz, G.711 mu-law, back to 16 kHz"

# describe() fields that differ between processes without changing the scores
_VOLATILE_CONFIG = frozenset({"load_seconds"})


def run_key(
    engines: Sequence[SttEngine],
    rows: Sequence[Row],
    dataset_files: Mapping[str, Path],
    threshold: float,
    phone: bool = False,
) -> str:
    """Identity of a scoring run: engines and their settings, the clips, the data
    files and the scorer. Results are carried over between attempts only when
    every one of these is unchanged."""
    identity = {
        "engines": [
            {"id": e.id, **{k: v for k, v in e.describe().items() if k not in _VOLATILE_CONFIG}}
            for e in engines
        ],
        "utterances": [r.utt_id for r in rows],
        "files": {name: file_sha256(path) for name, path in sorted(dataset_files.items())},
        "normaliser_version": NORMALISER_VERSION,
        "dish_match": [threshold, SPLIT_THRESHOLD, SHORT_FORM, METHOD],
    }
    if phone:
        identity["audio"] = PHONE_AUDIO
    blob = json.dumps(identity, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def phone_clips(rows: Sequence[Row], data_dir: Path, folder: Path) -> None:
    """Copies of the clips as the voice service would get them from a phone call (P15)."""
    for row in rows:
        pcm = pcm_frames((data_dir / row.path).read_bytes())
        write_atomic(folder / row.path, wav_bytes(phone_pcm16(pcm)))


class Checkpoint:
    """Clip results of one run, appended and flushed to disk as each clip is scored.

    Lines have the raw JSONL shape and live under the gitignored raw directory, so
    speaker deletion finds and cleans them like any other raw result file.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def for_run(cls, raw_dir: Path, key: str) -> Checkpoint:
        return cls(raw_dir / "checkpoints" / f"{key}.jsonl")

    def load(self) -> dict[ResultKey, UttResult]:
        """Results saved by earlier attempts. A line cut short by a crash is dropped
        (and removed from the file, so later appends start on a fresh line)."""
        if not self.path.is_file():
            return {}
        text = self.path.read_text(encoding="utf-8")
        kept: dict[ResultKey, UttResult] = {}
        lines: list[str] = []
        for line in text.splitlines():
            try:
                d = json.loads(line)
                result = UttResult(
                    **{
                        **d,
                        "dishes_expected": tuple(d["dishes_expected"]),
                        "dishes_found": tuple(d["dishes_found"]),
                        "dishes_missed": tuple(d["dishes_missed"]),
                    }
                )
            except (ValueError, TypeError, KeyError):
                continue
            kept[(result.engine, result.utt_id)] = result
            lines.append(line)
        if len(lines) != len(text.splitlines()) or (text and not text.endswith("\n")):
            write_atomic(self.path, "".join(f"{line}\n" for line in lines).encode("utf-8"))
        return kept

    def append(self, result: UttResult) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab") as f:
            f.write((json.dumps(asdict(result), ensure_ascii=False) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())

    def discard(self) -> None:
        self.path.unlink(missing_ok=True)


def verify_audio(rows: Sequence[Row], data_dir: Path) -> list[str]:
    """Problems with the clips the manifest names (missing, changed, wrong format)."""
    problems = []
    for row in rows:
        path = data_dir / row.path
        if not path.is_file():
            problems.append(f"{row.utt_id}: missing {row.path}")
            continue
        data = path.read_bytes()
        if sha256_bytes(data) != row.sha256:
            problems.append(f"{row.utt_id}: {row.path} changed since it was added (sha256)")
            continue
        try:
            require_dataset_format(data)
        except AudioFormatError as exc:
            problems.append(f"{row.utt_id}: {exc}")
    return problems


def evaluate(
    engines: Sequence[SttEngine],
    rows: Sequence[Row],
    data_dir: Path,
    vocab: Vocabulary,
    threshold: float = DEFAULT_THRESHOLD,
    clock: Callable[[], float] = time.perf_counter,
    progress: Callable[[str], None] | None = None,
    done: Mapping[ResultKey, UttResult] | None = None,
    on_result: Callable[[UttResult], None] | None = None,
) -> list[UttResult]:
    """Score every engine on every row. Results already in ``done`` (from an
    interrupted attempt of the same run) are reused, not transcribed again;
    ``on_result`` sees each new result as soon as it exists."""
    norm = vocab.normaliser
    matcher = DishMatcher(vocab.items, norm, threshold)
    done = done or {}
    results: list[UttResult] = []
    for engine in engines:
        try:
            if any((engine.id, row.utt_id) not in done for row in rows):
                engine.warm_up()
            for i, row in enumerate(rows, 1):
                prior = done.get((engine.id, row.utt_id))
                if prior is not None:
                    results.append(prior)
                    continue
                clip = Clip(row.utt_id, data_dir / row.path, row.duration_ms)
                error: str | None = None
                if isinstance(engine, Paced):
                    engine.wait_turn()  # rate-limit waits are not latency
                previous_call = engine.last_call if isinstance(engine, Retrying) else None
                started = clock()
                retries = 0
                try:
                    hypothesis = engine.transcribe(clip)
                    latency: float | None = round((clock() - started) * 1000, 1)
                    if isinstance(engine, Retrying) and engine.last_call is not None:
                        # time the attempt that succeeded; retry waits are not latency
                        latency = engine.last_call.request_ms
                        retries = engine.last_call.attempts - 1
                except EngineError as exc:
                    hypothesis, latency, error = "", None, str(exc)
                    retries = exc.retries
                    # A successful HTTP call can still have an invalid body.
                    # Exhausted requests leave the previous clip's stats in place.
                    if (
                        isinstance(engine, Retrying)
                        and engine.last_call is not None
                        and engine.last_call is not previous_call
                    ):
                        retries = engine.last_call.attempts - 1
                hyp_tokens = norm.tokens(hypothesis)
                outcome = dish_outcome(matcher, row.dish_ids, hyp_tokens)
                result = UttResult(
                    engine=engine.id,
                    utt_id=row.utt_id,
                    source=row.source,
                    speaker_id=row.speaker_id,
                    prompt_id=row.prompt_id,
                    duration_ms=row.duration_ms,
                    hypothesis=hypothesis,
                    hypothesis_norm=" ".join(hyp_tokens),
                    reference_norm=norm.text(row.ref_roman),
                    latency_ms=latency,
                    retries=retries,
                    error=error,
                    dishes_expected=outcome.expected,
                    dishes_found=outcome.found,
                    dishes_missed=outcome.missed,
                )
                results.append(result)
                if on_result:
                    on_result(result)
                if progress and (i % 25 == 0 or i == len(rows)):
                    progress(f"{engine.id}: {i}/{len(rows)}")
        finally:
            engine.close()
    return results


def _subset_summary(
    results: Sequence[UttResult], price: Price, usd_inr: float
) -> dict[str, object]:
    refs = [r.reference_norm for r in results]
    hyps = [r.hypothesis_norm for r in results]
    words = word_edits(refs, hyps)
    chars = char_edits(refs, hyps)
    dishes = dish_counts([DishOutcome(r.dishes_expected, r.dishes_found) for r in results])
    latencies = [r.latency_ms for r in results if r.latency_ms is not None]
    minutes = sum(r.duration_ms for r in results) / 60_000
    cost = price.cost_inr([r.duration_ms for r in results], usd_inr)
    return {
        "utterances": len(results),
        "speakers": len({r.speaker_id for r in results}),
        "audio_minutes": round(minutes, 2),
        "failures": sum(1 for r in results if r.error),
        "retries": sum(r.retries for r in results),
        "wer": round(words.rate, 4),
        "words": asdict(words),
        "cer": round(chars.rate, 4),
        "chars": asdict(chars),
        "dish_error_rate": round(dishes.error_rate, 4),
        "dishes": {"expected": dishes.expected, "missed": dishes.missed, "extra": dishes.extra},
        "latency_ms": (
            {
                "p50": percentile(latencies, 50),
                "p95": percentile(latencies, 95),
                "mean": round(sum(latencies) / len(latencies), 1),
            }
            if latencies
            else None
        ),
        "estimated_cost_inr": round(cost, 2) if cost is not None else None,
    }


def git_commit() -> dict[str, object]:
    git = shutil.which("git")
    if git is None:
        return {"commit": None, "dirty": None}

    def run(*args: str) -> str:
        # fixed git subcommands, no user input
        return subprocess.run(  # noqa: S603
            [git, *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        return {"commit": run("rev-parse", "HEAD"), "dirty": bool(run("status", "--porcelain"))}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def summarize(
    results: Sequence[UttResult],
    rows: Sequence[Row],
    engines: Sequence[SttEngine],
    engine_prices: dict[str, str],
    prices: PricesFile,
    dataset_files: dict[str, Path],
    threshold: float,
    created_at: dt.datetime,
    resumed_clips: int = 0,
    phone: bool = False,
) -> dict[str, object]:
    sources = [s for s in SOURCES if any(r.source == s for r in rows)]
    engines_out = []
    for engine in engines:
        price = prices.prices[engine_prices[engine.id]]
        inr = price.per_minute_inr(prices.fx.usd_inr)
        subsets = {}
        for source in sources:
            subset = [r for r in results if r.engine == engine.id and r.source == source]
            if subset:
                subsets[source] = _subset_summary(subset, price, prices.fx.usd_inr)
        engines_out.append(
            {
                "id": engine.id,
                "config": dict(engine.describe()),
                "price": {
                    "label": price.label(),
                    "inr_per_minute": round(inr, 4) if inr is not None else None,
                    "min_billed_seconds": price.min_billed_seconds,
                    "note": price.note,
                    "source": str(price.source) if price.source else None,
                },
                "subsets": subsets,
            }
        )
    return {
        "suite": "asr",
        "created_at": created_at.isoformat(timespec="seconds"),
        "git": git_commit(),
        "machine": {
            "os": platform.system(),
            "processor": platform.processor(),
            "cpus": os.cpu_count(),
            "python": platform.python_version(),
        },
        "dataset": {
            **({"audio": PHONE_AUDIO} if phone else {}),
            "files": {
                name: {
                    "path": str(p.relative_to(REPO_ROOT)).replace("\\", "/"),
                    "sha256": file_sha256(p),
                }
                for name, p in dataset_files.items()
            },
            "sources": {
                s: {
                    "utterances": sum(1 for r in rows if r.source == s),
                    "speakers": len({r.speaker_id for r in rows if r.source == s}),
                }
                for s in sources
            },
        },
        "resumed_clips": resumed_clips,
        "normaliser_version": NORMALISER_VERSION,
        "dish_match": {
            "threshold": threshold,
            "split_window_threshold": SPLIT_THRESHOLD,
            "exact_below_letters": SHORT_FORM,
            "method": METHOD,
        },
        "latency": (
            "time to final transcript per clip, one request at a time; "
            "API engines: the round trip of the request that succeeded, upload from the "
            "dev machine included, retries and their waits left out (counted under Retries)"
        ),
        "prices": {
            "checked_on": prices.checked_on.isoformat(),
            "usd_inr": prices.fx.usd_inr,
            "fx_date": prices.fx.date.isoformat(),
            "fx_source": str(prices.fx.source),
        },
        "engines": engines_out,
    }


def write_outputs(
    summary: dict[str, object],
    results: Sequence[UttResult],
    results_dir: Path,
    raw_dir: Path,
    stamp: str,
    markdown: str,
) -> tuple[Path, Path, Path]:
    results_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)
    json_path = results_dir / f"{stamp}.json"
    md_path = results_dir / f"{stamp}.md"
    raw_path = raw_dir / f"{stamp}.jsonl"
    json_path.write_bytes(
        (json.dumps(summary, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    )
    md_path.write_bytes(markdown.encode("utf-8"))
    raw_path.write_bytes(
        "".join(json.dumps(asdict(r), ensure_ascii=False) + "\n" for r in results).encode("utf-8")
    )
    return json_path, md_path, raw_path


def stamp_for(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
