"""Eval entrypoint used by ``scripts/eval.sh <suite>``, ``scripts/asr.sh``,
``scripts/record.sh`` and ``scripts/report.sh``.

``run all`` runs every suite, one after the other, and fails if one of them does. With
``--offline`` it runs only those that need no paid API, recordings or live calls (the
nightly workflow). ``report`` rewrites the README's tables from the stored results.
"""

from __future__ import annotations

import argparse
import io
import sys
from collections.abc import Callable
from pathlib import Path

from orderbol_evals import readme
from orderbol_evals.agent import cli as agent_cli
from orderbol_evals.asr import cli as asr_cli
from orderbol_evals.asr import training_cli
from orderbol_evals.asr.paths import REPO_ROOT
from orderbol_evals.menu_search import cli as menu_search_cli
from orderbol_evals.voice import cli as voice_cli

SUITES: dict[str, Callable[[argparse.Namespace], int]] = {
    "asr": asr_cli.dispatch,
    "menu_search": menu_search_cli.dispatch,
    "agent": agent_cli.dispatch,
    "voice": voice_cli.dispatch,
}
OFFLINE = frozenset({"menu_search"})

EXIT_OK = 0
EXIT_FAILED = 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="orderbol-eval")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run an eval suite")
    run.add_argument("suite", choices=[*SUITES, "all"])
    run.add_argument(
        "--offline",
        action="store_true",
        help="with 'all': only suites without paid APIs, recordings or live calls",
    )
    asr_cli.add_run_arguments(run)
    menu_search_cli.add_run_arguments(run)
    agent_cli.add_run_arguments(run)
    voice_cli.add_run_arguments(run)
    report = sub.add_parser("report", help="regenerate README tables from the latest results")
    report.add_argument("--check", action="store_true", help="change nothing; fail if out of date")
    asr_cli.add_parsers(sub)
    training_cli.add_parsers(sub)
    menu_search_cli.add_parsers(sub)
    agent_cli.add_parsers(sub)
    voice_cli.add_parsers(sub)
    return parser


def run_all(args: argparse.Namespace) -> int:
    outcome: dict[str, str] = {}
    for name, dispatch in SUITES.items():
        if args.offline and name not in OFFLINE:
            outcome[name] = "skipped (offline)"
            continue
        sys.stdout.write(f"\n===== {name} =====\n")
        sys.stdout.flush()
        code = dispatch(args)
        outcome[name] = "ok" if code == EXIT_OK else f"FAILED (exit {code})"
    sys.stdout.write("\n")
    for name, result in outcome.items():
        sys.stdout.write(f"{name:<12} {result}\n")
    failed = any(result.startswith("FAILED") for result in outcome.values())
    return EXIT_FAILED if failed else EXIT_OK


def report(*, check: bool, root: Path = REPO_ROOT) -> int:
    try:
        current = readme.write(root / "README.md", root / "evals" / "results", check=check)
    except readme.ReportError as exc:
        sys.stderr.write(f"{exc}\n")
        return EXIT_FAILED
    if check and not current:
        sys.stderr.write("README tables are out of date: run scripts/report.sh\n")
        return EXIT_FAILED
    sys.stdout.write("README tables: up to date\n" if current else "README tables: rewritten\n")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")  # a Windows console is not, and Hindi fails
    args = build_parser().parse_args(argv)
    if args.command == "run":
        return run_all(args) if args.suite == "all" else SUITES[args.suite](args)
    if args.command == "asr":
        return asr_cli.dispatch(args)
    if args.command == "asr-train":
        return training_cli.dispatch(args)
    if args.command == "menu-search":
        return menu_search_cli.dispatch(args)
    if args.command == "agent":
        return agent_cli.dispatch(args)
    if args.command == "voice":
        return voice_cli.dispatch(args)
    return report(check=args.check)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
