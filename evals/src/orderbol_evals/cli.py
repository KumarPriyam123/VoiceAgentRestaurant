"""Eval entrypoint used by ``scripts/eval.sh <suite>``, ``scripts/asr.sh``,
``scripts/record.sh`` and ``scripts/report.sh``.

Suites are added by the phases that own them. Until a suite exists, asking for
it exits non-zero with the phase that will build it, so nothing reports a
number that was never measured.
"""

from __future__ import annotations

import argparse
import io
import sys

from orderbol_evals.agent import cli as agent_cli
from orderbol_evals.asr import cli as asr_cli
from orderbol_evals.menu_search import cli as menu_search_cli
from orderbol_evals.voice import cli as voice_cli

# suite name -> phase that implements it; None once built
PLANNED_SUITES: dict[str, str | None] = {
    "asr": None,
    "menu_search": None,
    "agent": None,
    "voice": None,
    "all": "P12",
}

EXIT_NOT_IMPLEMENTED = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="orderbol-eval")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run an eval suite")
    run.add_argument("suite", choices=sorted(PLANNED_SUITES))
    asr_cli.add_run_arguments(run)
    menu_search_cli.add_run_arguments(run)
    agent_cli.add_run_arguments(run)
    voice_cli.add_run_arguments(run)
    sub.add_parser("report", help="regenerate README tables from the latest results")
    asr_cli.add_parsers(sub)
    menu_search_cli.add_parsers(sub)
    agent_cli.add_parsers(sub)
    voice_cli.add_parsers(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")  # a Windows console is not, and Hindi fails
    args = build_parser().parse_args(argv)
    if args.command == "run":
        phase = PLANNED_SUITES[args.suite]
        if phase is not None:
            sys.stderr.write(
                f"eval suite '{args.suite}' is not implemented yet (built in {phase})\n"
            )
            return EXIT_NOT_IMPLEMENTED
        if args.suite == "menu_search":
            return menu_search_cli.dispatch(args)
        if args.suite == "agent":
            return agent_cli.dispatch(args)
        if args.suite == "voice":
            return voice_cli.dispatch(args)
        return asr_cli.dispatch(args)
    if args.command == "asr":
        return asr_cli.dispatch(args)
    if args.command == "menu-search":
        return menu_search_cli.dispatch(args)
    if args.command == "agent":
        return agent_cli.dispatch(args)
    if args.command == "voice":
        return voice_cli.dispatch(args)
    sys.stderr.write("report generation is not implemented yet (built in P12)\n")
    return EXIT_NOT_IMPLEMENTED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
