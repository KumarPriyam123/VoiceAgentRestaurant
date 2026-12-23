"""``orderbol-eval run voice`` and ``orderbol-eval voice check|sheet``.

The run costs nothing: it scores calls that a person has already made.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
from typing import Any

import httpx2

from orderbol_core.seed import build_rows, load_menu
from orderbol_evals.agent.dataset import MenuIndex
from orderbol_evals.asr.paths import RAW_RESULTS_DIR, REPO_ROOT, RESULTS_DIR
from orderbol_evals.asr.runner import git_commit, stamp_for
from orderbol_evals.settings import Settings
from orderbol_evals.voice.dataset import SCRIPTS, Scripts, check, load, sheet
from orderbol_evals.voice.report import markdown
from orderbol_evals.voice.scoring import (
    PIPELINES,
    ScriptedCall,
    collect,
    missing,
    score,
    summarize,
)
from pycommon.settings import secret_value

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
SUITE = "voice"
TIMEOUT_S = 10.0


def _err(msg: str) -> None:
    sys.stderr.write(msg + "\n")


def _out(msg: str) -> None:
    sys.stdout.write(msg + "\n")


def _time(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.astimezone()  # local time


def add_run_arguments(run: argparse.ArgumentParser) -> None:
    group = run.add_argument_group("voice")
    group.add_argument(
        "--setup",
        help="who called and on what, for the report: 'one speaker, laptop microphone, ...'",
    )
    group.add_argument("--since", type=_time, help="ignore calls before this ISO time")


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    voice = sub.add_parser("voice", help="voice comparison scripts").add_subparsers(
        dest="voice_command", required=True
    )
    voice.add_parser("check", help="validate scripts.yaml against the menu seed")
    sheet_cmd = voice.add_parser("sheet", help="print what the caller says, with addresses")
    sheet_cmd.add_argument("--page", default="http://localhost:3000/call")


def build_run(
    scripts: Scripts,
    found: dict[tuple[str, str], ScriptedCall],
    menu: MenuIndex,
    *,
    setup: str,
    created_at: dt.datetime,
) -> dict[str, Any]:
    calls = {
        pipeline: [
            score(s, found[pipeline, s.id], menu)
            for s in scripts.scripts
            if (pipeline, s.id) in found
        ]
        for pipeline in PIPELINES
    }
    return {
        "suite": SUITE,
        "created_at": created_at.isoformat(),
        "git": git_commit(),
        "kind": "live calls spoken by a person",
        "setup": setup,
        "dataset": {
            "path": str(SCRIPTS.relative_to(REPO_ROOT)).replace("\\", "/"),
            "version": scripts.version,
            "sha256": hashlib.sha256(SCRIPTS.read_bytes()).hexdigest(),
        },
        "missing": missing(scripts, found),
        "prices_as_of": sorted(
            {s["prices_as_of"] for scores in calls.values() for s in scores if s["prices_as_of"]}
        ),
        "summaries": [summarize(p, scores) for p, scores in calls.items()],
        "calls": calls,
    }


def cmd_run(
    args: argparse.Namespace, settings: Settings, transport: httpx2.BaseTransport | None = None
) -> int:
    if not args.setup:
        _err("--setup is required: the numbers mean nothing without who called and on what")
        return EXIT_USAGE
    if settings.internal_token_voice is None:
        _err("INTERNAL_TOKEN_VOICE is not set")
        return EXIT_USAGE
    scripts = load()
    menu = MenuIndex.of(build_rows(load_menu()))
    headers = {"authorization": f"Bearer {secret_value(settings.internal_token_voice)}"}
    try:
        with httpx2.Client(
            base_url=settings.core_url, headers=headers, timeout=TIMEOUT_S, transport=transport
        ) as core:
            found = collect(core, scripts, since=args.since)
    except httpx2.HTTPError as exc:
        _err(f"core did not answer ({type(exc).__name__}); is scripts/dev.sh running?")
        return EXIT_FAILED
    if not found:
        _err("no scripted calls yet: see `uv run orderbol-eval voice sheet`")
        return EXIT_FAILED
    now = dt.datetime.now(dt.UTC)
    run = build_run(scripts, found, menu, setup=args.setup, created_at=now)
    # Only a full set of calls is a result; anything less stays out of git.
    out_dir = RAW_RESULTS_DIR / f"{SUITE}_partial" if run["missing"] else RESULTS_DIR / SUITE
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = stamp_for(now)
    text = markdown(run)
    (out_dir / f"{stamp}.json").write_bytes(
        (json.dumps(run, indent=2, ensure_ascii=False) + "\n").encode()
    )
    (out_dir / f"{stamp}.md").write_bytes(text.encode())
    _out(text)
    _out(f"wrote {out_dir / stamp}.json and .md")
    if run["missing"]:
        _err(f"INCOMPLETE: {len(run['missing'])} calls are missing")
        return EXIT_FAILED
    return EXIT_OK


def dispatch(args: argparse.Namespace, settings: Settings | None = None) -> int:
    if args.command == "run":
        return cmd_run(args, settings or Settings())
    if args.voice_command == "sheet":
        _out(sheet(load(), args.page))
        return EXIT_OK
    problems = check(load(), MenuIndex.of(build_rows(load_menu())))
    for problem in problems:
        _err(problem)
    if not problems:
        _out("voice scripts: ok")
    return EXIT_FAILED if problems else EXIT_OK
