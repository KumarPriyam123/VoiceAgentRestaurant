"""``orderbol-eval asr ...`` subcommands and ``orderbol-eval run asr``."""

from __future__ import annotations

import argparse
import datetime as dt
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

from orderbol_evals.asr import paths
from orderbol_evals.asr.config import FasterWhisperConfig, load_engines, load_prices, load_synthetic
from orderbol_evals.asr.dataset import check_dataset
from orderbol_evals.asr.dishes import DEFAULT_THRESHOLD
from orderbol_evals.asr.engines import build_engine, data_use_problems, missing_keys
from orderbol_evals.asr.engines.base import EngineError
from orderbol_evals.asr.engines.local import download, is_downloaded, model_dir
from orderbol_evals.asr.manifest import SOURCES, read_manifest
from orderbol_evals.asr.prompts import generate_prompts, prompts_csv, read_prompts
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
from orderbol_evals.asr.speakers import load_consent_text
from orderbol_evals.asr.vocab import Vocabulary
from orderbol_evals.settings import Settings

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

Ask = Callable[[str], str]


def _err(msg: str) -> None:
    sys.stderr.write(msg + "\n")


def _out(msg: str) -> None:
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def _confirm(ask: Ask, question: str) -> bool:
    return ask(f"{question} Type yes to continue: ").strip().lower() == "yes"


class Paths:
    def __init__(self, asr_dir: Path, data_dir: Path, results_dir: Path) -> None:
        self.asr_dir = asr_dir
        self.data_dir = data_dir
        self.results_dir = results_dir

    @property
    def manifest(self) -> Path:
        return self.asr_dir / "manifest.csv"

    @property
    def prompts(self) -> Path:
        return self.asr_dir / "prompts.csv"

    @property
    def test_speakers(self) -> Path:
        return self.asr_dir / "TEST_SPEAKERS.txt"

    @property
    def lexicon_classes(self) -> Path:
        return self.asr_dir / "lexicon_classes.txt"

    @property
    def models(self) -> Path:
        return self.data_dir / "models"

    @property
    def phone_dir(self) -> Path:
        """Copies of the clips as they sound by phone; there only while they are scored."""
        return self.data_dir / "phone"

    @property
    def raw_dir(self) -> Path:
        return self.results_dir / "raw" / "asr"


def default_paths(settings: Settings) -> Paths:
    return Paths(paths.ASR_DIR, settings.asr_data_dir, paths.RESULTS_DIR)


# ---------- subcommands ----------


def lexicon_classes_text(vocab: Vocabulary) -> str:
    lines = [
        "# Spelling classes of the ASR normaliser (generated: orderbol-eval asr lexicon --write).",
        "# Each line: canonical <- other spellings. Review every change to this file.",
    ]
    for group in sorted(vocab.lexicon.classes()):
        if len(group) > 1:
            rep = vocab.lexicon.canonical(group[0])
            others = [t for t in group if t != rep]
            lines.append(f"{rep} <- {' '.join(others)}")
    return "\n".join(lines) + "\n"


def cmd_prompts(args: argparse.Namespace, p: Paths) -> int:
    vocab = Vocabulary.load(p.asr_dir)
    text = prompts_csv(generate_prompts(vocab))
    current = p.prompts.read_text(encoding="utf-8") if p.prompts.exists() else ""
    if args.check:
        if current != text:
            _err("prompts.csv is out of date: run orderbol-eval asr prompts")
            return EXIT_FAILED
        _out("prompts.csv is up to date")
        return EXIT_OK
    p.prompts.write_bytes(text.encode("utf-8"))
    _out(f"wrote {p.prompts} ({text.count(chr(10)) - 1} prompts)")
    return EXIT_OK


def cmd_lexicon(args: argparse.Namespace, p: Paths) -> int:
    text = lexicon_classes_text(Vocabulary.load(p.asr_dir))
    if args.write:
        p.lexicon_classes.write_bytes(text.encode("utf-8"))
        _out(f"wrote {p.lexicon_classes}")
    elif args.check:
        current = (
            p.lexicon_classes.read_text(encoding="utf-8") if p.lexicon_classes.exists() else ""
        )
        if current != text:
            _err("lexicon_classes.txt is out of date: run orderbol-eval asr lexicon --write")
            return EXIT_FAILED
        _out("lexicon_classes.txt is up to date")
    else:
        _out(text.rstrip())
    return EXIT_OK


def cmd_check(args: argparse.Namespace, p: Paths) -> int:
    vocab = Vocabulary.load(p.asr_dir)
    problems = check_dataset(
        vocab,
        read_prompts(p.prompts),
        read_manifest(p.manifest),
        p.test_speakers,
        None if args.no_audio else p.data_dir,
        load_consent_text(p.asr_dir / "CONSENT.md").version,
    )
    for problem in problems:
        _err(problem)
    if problems:
        return EXIT_FAILED
    _out("dataset is consistent")
    return EXIT_OK


def cmd_models(args: argparse.Namespace, p: Paths, ask: Ask) -> int:
    configs = [
        e
        for e in load_engines(p.asr_dir).engines
        if isinstance(e, FasterWhisperConfig) and e.repo is not None
    ]
    missing = [c for c in configs if not is_downloaded(p.models, c)]
    if not missing:
        _out("all faster-whisper models are present")
        return EXIT_OK
    _out("Will download from huggingface.co (MIT-licensed CTranslate2 conversions):")
    for c in missing:
        _out(f"  {c.repo}@{(c.revision or '')[:12]} -> {model_dir(p.models, c)}")
    _out("Sizes on 2026-12-07: faster-whisper-small 486 MB, large-v3-turbo 1,622 MB.")
    if not args.yes and not _confirm(ask, "Download?"):
        _err("cancelled")
        return EXIT_FAILED
    for c in missing:
        _out(f"downloading {c.repo} ...")
        download(p.models, c)
    _out("done")
    return EXIT_OK


def cmd_synth(args: argparse.Namespace, p: Paths, settings: Settings, ask: Ask) -> int:
    from orderbol_evals.asr.tts import SarvamTts, plan, synthesize_set

    cfg = load_synthetic(p.asr_dir)
    work = plan(cfg, read_prompts(p.prompts), args.voice)
    cost = work.cost_inr(cfg.tts_price_inr_per_1k_chars)
    _out(
        f"{len(work.prompts)} prompts x {len(work.voices)} voices = "
        f"{len(work.prompts) * len(work.voices)} clips, {work.characters:,} characters, "
        f"at most ₹{cost:.2f} with {cfg.model} (₹{cfg.tts_price_inr_per_1k_chars}/1k chars, "
        "excl. GST; existing clips are skipped)."
    )
    if not args.yes and not _confirm(ask, "Synthesise (paid API)?"):
        _err("cancelled")
        return EXIT_FAILED
    try:
        tts = SarvamTts(cfg, settings.sarvam_api_key)
    except EngineError as exc:
        _err(str(exc))
        return EXIT_FAILED
    try:
        synthesize_set(
            tts.synthesize, work, read_manifest(p.manifest), p.data_dir, p.manifest, _out
        )
    except EngineError as exc:
        _err(f"stopped: {exc} (clips made so far are in the manifest; re-run to resume)")
        return EXIT_FAILED
    finally:
        tts.close()
    _out("synthetic set complete")
    return EXIT_OK


def cmd_record(args: argparse.Namespace, p: Paths) -> int:
    from orderbol_evals.asr.record import Console, Session, SoundDeviceRecorder

    if args.list_devices:
        import sounddevice as sd

        _out(str(sd.query_devices()))
        return EXIT_OK
    if not args.speaker:
        _err("--speaker is required")
        return EXIT_USAGE
    device: int | str | None = (
        int(args.device) if args.device and args.device.isdigit() else args.device
    )
    session = Session(
        speaker=args.speaker,
        data_dir=p.data_dir,
        manifest_path=p.manifest,
        test_speakers_path=p.test_speakers,
        prompts=read_prompts(p.prompts),
        consent=load_consent_text(p.asr_dir / "CONSENT.md"),
        recorder=SoundDeviceRecorder(device),
        console=Console(),
    )
    session.run(args.count)
    return EXIT_OK


def cmd_delete(args: argparse.Namespace, p: Paths, ask: Ask) -> int:
    from orderbol_evals.asr.speakers import delete_speaker, plan_deletion

    rows = read_manifest(p.manifest)
    work = plan_deletion(args.speaker, p.data_dir, rows, p.raw_dir, p.test_speakers)
    if work.empty:
        _out(f"nothing stored for {args.speaker}")
        return EXIT_OK
    _out(f"Permanently delete everything stored for {args.speaker}:")
    for line in work.describe():
        _out(f"  - {line}")
    _out("This cannot be undone.")
    if (
        not args.yes
        and ask(f"Type the speaker id ({args.speaker}) to confirm: ").strip() != args.speaker
    ):
        _err("cancelled")
        return EXIT_FAILED
    # left behind only if a run was killed
    shutil.rmtree(p.phone_dir, ignore_errors=True)
    delete_speaker(work, p.data_dir, rows, p.manifest, p.test_speakers, dt.datetime.now(dt.UTC))
    _out(f"deleted {args.speaker}. Commit the manifest and TEST_SPEAKERS.txt changes, then")
    _out(
        "re-run scripts/eval.sh asr: earlier results files still include this speaker "
        "in their averages."
    )
    return EXIT_OK


def cmd_run(args: argparse.Namespace, p: Paths, settings: Settings, ask: Ask) -> int:
    vocab = Vocabulary.load(p.asr_dir)
    engines_cfg = load_engines(p.asr_dir)
    prices = load_prices(p.asr_dir)
    try:
        configs = engines_cfg.by_id(args.engine)
    except ValueError as exc:
        _err(str(exc))
        return EXIT_USAGE
    if not args.engine:
        # the project's own model (P08) takes part once it has been trained
        untrained = {
            c.id
            for c in configs
            if isinstance(c, FasterWhisperConfig) and c.path and not is_downloaded(p.models, c)
        }
        for name in sorted(untrained):
            _out(f"{name}: not trained yet, left out")
        configs = [c for c in configs if c.id not in untrained]
    rows = [r for r in read_manifest(p.manifest) if args.source in (None, r.source)]
    if args.limit:
        rows = [r for s in SOURCES for r in [x for x in rows if x.source == s][: args.limit]]
    if not rows:
        _err(
            "no utterances in the manifest: record (scripts/record.sh) "
            "or synthesise (scripts/asr.sh synth) first"
        )
        return EXIT_USAGE
    problems = check_dataset(
        vocab,
        read_prompts(p.prompts),
        rows,
        p.test_speakers,
        p.data_dir,
        load_consent_text(p.asr_dir / "CONSENT.md").version,
    )
    if problems:
        for problem in problems[:20]:
            _err(problem)
        _err(f"{len(problems)} dataset problem(s); fix them before scoring")
        return EXIT_FAILED
    absent = [
        c.id
        for c in configs
        if isinstance(c, FasterWhisperConfig) and not is_downloaded(p.models, c)
    ]
    if absent:
        _err(
            f"model weights missing for {absent}: run scripts/asr.sh models, "
            "or train the project's own (ml/asr/README.md)"
        )
        return EXIT_FAILED
    refused = data_use_problems(configs, {r.source for r in rows}, settings)
    if refused:
        for problem in refused:
            _err(problem)
        return EXIT_FAILED
    keys = missing_keys(configs, settings)
    if keys:
        _err(
            f"{', '.join(keys)} not set in .env "
            "(needed by the chosen engines; or pick others with --engine)"
        )
        return EXIT_FAILED
    try:
        engines = [build_engine(c, settings, vocab, p.models) for c in configs]
    except EngineError as exc:
        _err(str(exc))
        return EXIT_FAILED
    dataset_files = {
        "manifest": p.manifest,
        "prompts": p.prompts,
        "templates": p.asr_dir / "templates.yaml",
        "lexicon": p.asr_dir / "lexicon.yaml",
        "spoken_forms": p.asr_dir / "spoken_forms.yaml",
        "engines": p.asr_dir / "engines.yaml",
        "prices": p.asr_dir / "prices.yaml",
    }
    checkpoint = Checkpoint.for_run(
        p.raw_dir, run_key(engines, rows, dataset_files, args.threshold, args.phone)
    )
    if args.fresh:
        checkpoint.discard()
    done = checkpoint.load()
    if done:
        _out(
            f"resuming: {len(done)} of {len(rows) * len(engines)} clip results kept from an "
            f"interrupted attempt ({checkpoint.path}); --fresh starts over"
        )
    minutes = sum(r.duration_ms for r in rows) / 60_000
    paid = []
    for c in configs:
        todo = [r.duration_ms for r in rows if (c.id, r.utt_id) not in done]
        cost = prices.prices[c.price].cost_inr(todo, prices.fx.usd_inr)
        if cost:
            paid.append(f"{c.id} ≈ ₹{cost:.2f}")
    _out(f"{len(rows)} clips, {minutes:.1f} min of audio, {len(configs)} engine(s).")
    if paid:
        _out("Estimated API cost at list prices (prices.yaml): " + ", ".join(paid))
        _out("Free tiers or credits may cover some of it; the provider bills what they don't.")
        if not args.yes and not _confirm(ask, "Run paid transcription?"):
            for engine in engines:
                engine.close()
            _err("cancelled")
            return EXIT_FAILED
    started = dt.datetime.now(dt.UTC)
    try:
        if args.phone:
            phone_clips(rows, p.data_dir, p.phone_dir)
        results = evaluate(
            engines,
            rows,
            p.phone_dir if args.phone else p.data_dir,
            vocab,
            args.threshold,
            progress=_out,
            done=done,
            on_result=checkpoint.append,
        )
    except EngineError as exc:
        _err(f"stopped: {exc}")
        _err(f"finished clips are kept in {checkpoint.path}; the same command resumes")
        return EXIT_FAILED
    finally:
        shutil.rmtree(p.phone_dir, ignore_errors=True)
    summary = summarize(
        results,
        rows,
        engines,
        {c.id: c.price for c in configs},
        prices,
        dataset_files,
        args.threshold,
        started,
        resumed_clips=len(done),
        phone=args.phone,
    )
    stamp = stamp_for(started)
    md = markdown(summary)
    json_path, md_path, raw_path = write_outputs(
        summary, results, p.results_dir / "asr", p.raw_dir, stamp, md
    )
    _out(md)
    checkpoint.discard()
    _out(f"wrote {json_path}, {md_path} and {raw_path} (raw, gitignored)")
    return EXIT_OK


# ---------- wiring ----------


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    asr = sub.add_parser("asr", help="speech-recognition dataset tools").add_subparsers(
        dest="asr_command", required=True
    )
    prompts = asr.add_parser("prompts", help="regenerate evals/asr/prompts.csv")
    prompts.add_argument("--check", action="store_true", help="fail if prompts.csv is stale")
    lex = asr.add_parser("lexicon", help="show the normaliser's spelling classes")
    lex.add_argument("--write", action="store_true")
    lex.add_argument("--check", action="store_true")
    check = asr.add_parser("check", help="validate manifest, prompts, consent and audio")
    check.add_argument("--no-audio", action="store_true", help="skip audio and consent checks")
    models = asr.add_parser("models", help="download the pinned faster-whisper weights")
    models.add_argument("--yes", action="store_true")
    synth = asr.add_parser("synth", help="make the synthetic (TTS) clips (paid API)")
    synth.add_argument("--voice", action="append", help="limit to these voices")
    synth.add_argument("--yes", action="store_true")
    record = asr.add_parser("record", help="record a consenting speaker")
    record.add_argument("--speaker", help="pseudonymous id, e.g. S01")
    record.add_argument("--count", type=int, default=30)
    record.add_argument("--device", help="input device index or name (see --list-devices)")
    record.add_argument("--list-devices", action="store_true")
    delete = asr.add_parser("delete", help="delete everything stored for a speaker")
    delete.add_argument("--speaker", required=True)
    delete.add_argument("--yes", action="store_true")


def add_run_arguments(run: argparse.ArgumentParser) -> None:
    run.add_argument("--engine", action="append", help="engine id from engines.yaml (repeatable)")
    run.add_argument("--source", choices=SOURCES, help="only real or only synthetic clips")
    run.add_argument("--limit", type=int, help="first N clips per source (smoke runs)")
    run.add_argument(
        "--phone", action="store_true", help="the clips as they sound after a phone call (P15)"
    )
    run.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    run.add_argument("--yes", action="store_true", help="skip the paid-API confirmation")
    run.add_argument(
        "--fresh",
        action="store_true",
        help="discard results kept from an interrupted attempt of the same run",
    )


def dispatch(
    args: argparse.Namespace,
    ask: Ask = input,
    settings: Settings | None = None,
    paths_: Paths | None = None,
) -> int:
    settings = settings or Settings()
    p = paths_ or default_paths(settings)
    if args.command == "run":
        return cmd_run(args, p, settings, ask)
    cmd = args.asr_command
    if cmd == "prompts":
        return cmd_prompts(args, p)
    if cmd == "lexicon":
        return cmd_lexicon(args, p)
    if cmd == "check":
        return cmd_check(args, p)
    if cmd == "models":
        return cmd_models(args, p, ask)
    if cmd == "synth":
        return cmd_synth(args, p, settings, ask)
    if cmd == "record":
        return cmd_record(args, p)
    if cmd == "delete":
        return cmd_delete(args, p, ask)
    raise AssertionError(cmd)  # pragma: no cover
