import pytest

from orderbol_evals.cli import EXIT_NOT_IMPLEMENTED, main


@pytest.mark.parametrize("suite", ["asr", "menu_search", "agent", "voice", "all"])
def test_unbuilt_suite_fails_loudly(suite: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", suite]) == EXIT_NOT_IMPLEMENTED
    assert "not implemented yet" in capsys.readouterr().err


def test_unknown_suite_is_rejected() -> None:
    with pytest.raises(SystemExit):
        main(["run", "nope"])


def test_report_not_implemented() -> None:
    assert main(["report"]) == EXIT_NOT_IMPLEMENTED
