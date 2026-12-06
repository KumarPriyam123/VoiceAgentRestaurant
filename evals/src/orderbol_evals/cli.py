"""Eval entrypoint used by ``scripts/eval.sh <suite>`` and ``scripts/report.sh``.

Suites are added by the phases that own them. Until a suite exists, asking for
it exits non-zero with the phase that will build it, so nothing reports a
number that was never measured.
"""

from __future__ import annotations

import argparse
import sys

# suite name -> phase that implements it
PLANNED_SUITES: dict[str, str] = {
    "asr": "P02",
    "menu_search": "P03",
    "agent": "P05",
    "voice": "P07",
    "all": "P12",
}

EXIT_NOT_IMPLEMENTED = 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orderbol-eval")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run an eval suite")
    run.add_argument("suite", choices=sorted(PLANNED_SUITES))
    sub.add_parser("report", help="regenerate README tables from the latest results")
    args = parser.parse_args(argv)

    if args.command == "run":
        phase = PLANNED_SUITES[args.suite]
        sys.stderr.write(f"eval suite '{args.suite}' is not implemented yet (built in {phase})\n")
        return EXIT_NOT_IMPLEMENTED
    sys.stderr.write("report generation is not implemented yet (built in P12)\n")
    return EXIT_NOT_IMPLEMENTED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
