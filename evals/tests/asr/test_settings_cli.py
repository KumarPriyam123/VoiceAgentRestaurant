"""Settings and the orderbol-eval asr commands, including the paid-run guards."""

import argparse
import shutil
from pathlib import Path

import pytest
from asr_testkit import add_clip, prompts

from orderbol_evals.asr import cli as asr_cli
from orderbol_evals.asr.manifest import write_manifest
from orderbol_evals.asr.paths import ASR_DIR, REPO_ROOT
from orderbol_evals.cli import EXIT_NOT_IMPLEMENTED, build_parser, main
from orderbol_evals.settings import Settings


def test_empty_keys_are_unset_and_data_dir_is_from_repo_root() -> None:
    s = Settings(openai_api_key="", sarvam_api_key="", asr_data_dir=Path("data/asr"))
    assert s.openai_api_key is None
    assert s.sarvam_api_key is None
    assert s.asr_data_dir == REPO_ROOT / "data" / "asr"


def test_committed_files_pass_the_cli_checks(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["asr", "prompts", "--check"]) == 0
    assert main(["asr", "lexicon", "--check"]) == 0
    assert main(["asr", "check", "--no-audio"]) == 0
    assert "dataset is consistent" in capsys.readouterr().out


@pytest.fixture
def workspace(tmp_path: Path) -> asr_cli.Paths:
    asr_dir = tmp_path / "asr"
    shutil.copytree(ASR_DIR, asr_dir)
    data_dir = tmp_path / "data"
    rows = [add_clip(data_dir, prompts()[0], "synthetic", "tts-kavya_hi_conversational")]
    write_manifest(asr_dir / "manifest.csv", rows)
    return asr_cli.Paths(asr_dir, data_dir, tmp_path / "results")


def run_asr(
    workspace: asr_cli.Paths, argv: list[str], settings: Settings, answers: list[str]
) -> tuple[int, list[str]]:
    asked: list[str] = []

    def ask(question: str) -> str:
        asked.append(question)
        return answers.pop(0)

    args: argparse.Namespace = build_parser().parse_args(["run", "asr", *argv])
    return asr_cli.dispatch(args, ask=ask, settings=settings, paths_=workspace), asked


NO_KEYS = Settings(openai_api_key="", sarvam_api_key="")
FAKE_KEYS = Settings(openai_api_key="sk-not-real", sarvam_api_key="not-real")


def test_unknown_engine(workspace: asr_cli.Paths) -> None:
    code, _ = run_asr(workspace, ["--engine", "nope"], NO_KEYS, [])
    assert code == asr_cli.EXIT_USAGE


def test_missing_key_stops_before_any_question(
    workspace: asr_cli.Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    code, asked = run_asr(workspace, ["--engine", "openai-gpt-transcribe"], NO_KEYS, [])
    assert code == asr_cli.EXIT_FAILED
    assert asked == []
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_missing_weights_stop_before_any_question(
    workspace: asr_cli.Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    code, asked = run_asr(workspace, ["--engine", "fw-small"], NO_KEYS, [])
    assert code == asr_cli.EXIT_FAILED
    assert asked == []
    assert "scripts/asr.sh models" in capsys.readouterr().err


def test_paid_run_asks_with_a_cost_estimate_and_can_be_declined(
    workspace: asr_cli.Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    code, asked = run_asr(workspace, ["--engine", "sarvam-saaras-v4-codemix"], FAKE_KEYS, ["no"])
    assert code == asr_cli.EXIT_FAILED
    assert len(asked) == 1
    assert "paid" in asked[0]
    captured = capsys.readouterr()
    assert "Estimated API cost" in captured.out
    assert "₹" in captured.out
    assert "cancelled" in captured.err
    assert not workspace.results_dir.exists()


def test_dataset_problems_stop_the_run(
    workspace: asr_cli.Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    for wav in workspace.data_dir.rglob("*.wav"):
        wav.write_bytes(b"changed")
    code, _ = run_asr(workspace, ["--engine", "fw-small"], NO_KEYS, [])
    assert code == asr_cli.EXIT_FAILED
    assert "changed since it was added" in capsys.readouterr().err


@pytest.mark.parametrize("suite", ["menu_search", "agent", "voice", "all"])
def test_other_suites_still_unbuilt(suite: str) -> None:
    assert main(["run", suite]) == EXIT_NOT_IMPLEMENTED
