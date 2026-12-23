import argparse
from collections.abc import Callable

import pytest

from orderbol_evals import cli


def _suites(ran: list[str], **codes: int) -> dict[str, Callable[[argparse.Namespace], int]]:
    def suite(name: str) -> Callable[[argparse.Namespace], int]:
        def run(_: argparse.Namespace) -> int:
            ran.append(name)
            return codes.get(name, 0)

        return run

    return {name: suite(name) for name in cli.SUITES}


def test_unknown_suite_is_rejected() -> None:
    with pytest.raises(SystemExit):
        cli.main(["run", "nope"])


def test_all_runs_every_suite_and_fails_if_one_does(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ran: list[str] = []
    monkeypatch.setattr(cli, "SUITES", _suites(ran, agent=1))
    assert cli.main(["run", "all"]) == 1
    assert ran == ["asr", "menu_search", "agent", "voice"]  # one failure stops nothing
    out = capsys.readouterr().out
    assert "agent        FAILED (exit 1)" in out
    assert "voice        ok" in out


def test_offline_runs_nothing_that_costs_money(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []
    monkeypatch.setattr(cli, "SUITES", _suites(ran))
    assert cli.main(["run", "all", "--offline"]) == 0
    assert ran == ["menu_search"]
