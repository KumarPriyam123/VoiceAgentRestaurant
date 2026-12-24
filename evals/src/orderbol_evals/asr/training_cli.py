"""``orderbol-eval asr-train ...``: the data side of the speech model (P08).

``scripts/finetune.sh`` calls it. The training itself is ``ml/asr/train.py``, which has an
environment of its own.
"""

from __future__ import annotations

import argparse
import datetime as dt
from collections.abc import Callable
from pathlib import Path

from orderbol_evals.asr import paths
from orderbol_evals.asr.cli import EXIT_FAILED, EXIT_OK, EXIT_USAGE, _err, _out
from orderbol_evals.asr.manifest import TRAINING_SPEAKER, read_manifest
from orderbol_evals.asr.prompts import prompts_csv, read_prompts
from orderbol_evals.asr.speakers import load_consent_text, read_test_speakers
from orderbol_evals.asr.training import (
    DEFAULT_TRAINING_DATA,
    TRAINING_DIR,
    Clip,
    TrainingDataError,
    collect,
    find_leakage,
    load_config,
    read_prepared,
    said_in_test_set,
    summary,
    training_sentences,
    write_prepared,
)
from orderbol_evals.asr.vocab import Vocabulary

Ask = Callable[[str], str]


class Files:
    def __init__(
        self,
        data: Path = DEFAULT_TRAINING_DATA,
        training: Path = TRAINING_DIR,
        test: Path = paths.ASR_DIR,
    ) -> None:
        self.data = data
        self.prepared = data / "prepared"
        self.manifest = data / "manifest.csv"
        self.config = training / "data.yaml"
        self.sentences = training / "sentences.csv"
        self.consent = training / "CONSENT_TRAINING.md"
        self.test = test
        self.test_manifest = test / "manifest.csv"
        self.test_prompts = test / "prompts.csv"
        self.test_speakers = test / "TEST_SPEAKERS.txt"


def cmd_sentences(args: argparse.Namespace, f: Files) -> int:
    vocab = Vocabulary.load(f.test)
    made = training_sentences(vocab, load_config(f.config), read_prompts(f.test_prompts))
    text = prompts_csv(made)
    if args.check:
        if not f.sentences.exists() or f.sentences.read_text(encoding="utf-8") != text:
            _err("sentences.csv is out of date: run scripts/finetune.sh sentences")
            return EXIT_FAILED
        _out("sentences.csv is up to date")
        return EXIT_OK
    f.sentences.write_bytes(text.encode("utf-8"))
    _out(f"wrote {f.sentences} ({len(made)} sentences)")
    return EXIT_OK


def _leakage(clips: list[Clip], f: Files, vocab: Vocabulary) -> list[str]:
    rows = read_manifest(f.test_manifest)
    said = said_in_test_set(vocab.normaliser, read_prompts(f.test_prompts), rows)
    speakers = read_test_speakers(f.test_speakers)
    found = find_leakage(clips, rows, speakers, said, vocab.normaliser, f.data)
    _out(
        f"overlap with the test set: {len(found.speakers)} speakers, "
        f"{len(found.sentences)} sentences, {len(found.recordings)} recordings; "
        f"{len(found.split_speakers)} speakers in both training and validation"
    )
    return found.problems


def cmd_prepare(args: argparse.Namespace, f: Files) -> int:
    cfg = load_config(f.config)
    vocab = Vocabulary.load(f.test)
    norm = vocab.normaliser
    rows = read_manifest(f.test_manifest)
    said = said_in_test_set(norm, read_prompts(f.test_prompts), rows)
    try:
        clips = collect(cfg, read_prompts(f.sentences), said, norm, f.data)
    except (TrainingDataError, OSError, ValueError) as exc:
        _err(str(exc))
        return EXIT_FAILED
    if not clips:
        _err(f"no training clips below {f.data}")
        return EXIT_FAILED
    problems = _leakage(clips, f, vocab)
    if problems:
        for problem in problems:
            _err(problem)
        _err("nothing written")
        return EXIT_FAILED
    facts = summary(clips, {"data.yaml": f.config, "sentences.csv": f.sentences})
    write_prepared(clips, facts, f.prepared)
    for split in ("train", "validation"):
        chosen = [c for c in clips if c.split == split]
        _out(f"{split}: {len(chosen)} clips, {sum(c.seconds for c in chosen) / 3600:.2f} h")
    _out(f"wrote {f.prepared}")
    return EXIT_OK


def cmd_leakage(args: argparse.Namespace, f: Files) -> int:
    if not (f.prepared / "train.jsonl").is_file():
        _err(f"nothing prepared in {f.prepared}: run scripts/finetune.sh prepare")
        return EXIT_USAGE
    problems = _leakage(read_prepared(f.prepared), f, Vocabulary.load(f.test))
    for problem in problems:
        _err(problem)
    return EXIT_FAILED if problems else EXIT_OK


def cmd_record(args: argparse.Namespace, f: Files, ask: Ask) -> int:
    from orderbol_evals.asr.record import TRAINING_USES, Console, Session, SoundDeviceRecorder

    if not TRAINING_SPEAKER.match(args.speaker):
        _err("training speakers have ids such as T01")
        return EXIT_USAGE
    question = "Has this person ever recorded test phrases (a code beginning with S)? (yes/no): "
    if ask(question).strip().lower() not in ("n", "no"):
        _err("Then they cannot record training phrases: the test would no longer be fair.")
        return EXIT_FAILED
    device = int(args.device) if args.device and args.device.isdigit() else args.device
    Session(
        speaker=args.speaker,
        data_dir=f.data,
        manifest_path=f.manifest,
        test_speakers_path=None,
        prompts=read_prompts(f.sentences),
        consent=load_consent_text(f.consent),
        recorder=SoundDeviceRecorder(device),
        console=Console(ask=ask),
        uses=TRAINING_USES,
        delete_command="scripts/finetune.sh delete",
    ).run(args.count)
    return EXIT_OK


def cmd_delete(args: argparse.Namespace, f: Files, ask: Ask) -> int:
    from orderbol_evals.asr.speakers import delete_speaker, plan_deletion

    if not TRAINING_SPEAKER.match(args.speaker):
        _err("training speakers have ids such as T01")
        return EXIT_USAGE
    rows = read_manifest(f.manifest)
    nowhere = f.data / "raw"  # training writes no per-clip results
    work = plan_deletion(args.speaker, f.data, rows, nowhere, f.test_speakers)
    if work.empty:
        _out(f"nothing stored for {args.speaker}")
        return EXIT_OK
    _out(f"Permanently delete everything stored for {args.speaker}:")
    for line in work.describe():
        _out(f"  - {line}")
    _out("This cannot be undone.")
    if ask(f"Type the speaker id ({args.speaker}) to confirm: ").strip() != args.speaker:
        _err("cancelled")
        return EXIT_FAILED
    delete_speaker(work, f.data, rows, f.manifest, f.test_speakers, dt.datetime.now(dt.UTC))
    for name in ("train.jsonl", "validation.jsonl", "summary.json"):
        (f.prepared / name).unlink(missing_ok=True)
    _out(f"deleted {args.speaker} here. Still to do by hand:")
    _out("  - delete the recordings from the private Kaggle dataset")
    _out("  - stop using any model trained with them, then prepare and train again")
    return EXIT_OK


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    top = sub.add_parser("asr-train", help="training data of the speech model (P08)")
    top.add_argument("--data", type=Path, default=DEFAULT_TRAINING_DATA)
    train = top.add_subparsers(dest="train_command", required=True)
    sentences = train.add_parser("sentences", help="regenerate ml/asr/sentences.csv")
    sentences.add_argument("--check", action="store_true", help="fail if it is out of date")
    train.add_parser("prepare", help="collect the clips, split them, refuse leakage")
    train.add_parser("leakage", help="compare the prepared data with the test set again")
    record = train.add_parser("record", help="record a speaker who agrees to training")
    record.add_argument("--speaker", required=True, help="T01, T02, ...")
    record.add_argument("--count", type=int, default=60)
    record.add_argument("--device", help="input device index or name")
    delete = train.add_parser("delete", help="delete everything stored for a speaker")
    delete.add_argument("--speaker", required=True)


def dispatch(args: argparse.Namespace, ask: Ask = input, files: Files | None = None) -> int:
    f = files or Files(args.data)
    if args.train_command == "record":
        return cmd_record(args, f, ask)
    if args.train_command == "delete":
        return cmd_delete(args, f, ask)
    commands = {"sentences": cmd_sentences, "prepare": cmd_prepare, "leakage": cmd_leakage}
    return commands[args.train_command](args, f)
