"""Settings and the orderbol-eval asr commands, including the paid-run guards."""

import argparse
import datetime as dt
import json
import shutil
from pathlib import Path

import pytest
from asr_testkit import add_clip, prompts

from orderbol_evals.asr import cli as asr_cli
from orderbol_evals.asr.engines.base import Clip
from orderbol_evals.asr.engines.fake import FakeEngine
from orderbol_evals.asr.manifest import read_manifest, write_manifest
from orderbol_evals.asr.paths import ASR_DIR, REPO_ROOT
from orderbol_evals.asr.speakers import add_test_speaker, load_consent_text, record_consent
from orderbol_evals.cli import build_parser, main
from orderbol_evals.settings import Settings


def test_empty_keys_are_unset_and_data_dir_is_from_repo_root() -> None:
    s = Settings(
        openai_api_key="",
        sarvam_api_key="",
        elevenlabs_api_key="",
        deepgram_api_key="",
        groq_api_key="",
        elevenlabs_training_opt_out="",
        asr_data_dir=Path("data/asr"),
    )
    assert s.openai_api_key is None
    assert s.sarvam_api_key is None
    assert s.elevenlabs_api_key is None
    assert s.deepgram_api_key is None
    assert s.groq_api_key is None
    assert s.elevenlabs_training_opt_out is False
    assert s.asr_data_dir == REPO_ROOT / "data" / "asr"
    assert Settings(elevenlabs_training_opt_out="true").elevenlabs_training_opt_out is True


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


def test_own_model_is_left_out_of_a_full_run_until_it_is_trained(
    workspace: asr_cli.Paths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("orderbol_evals.asr.engines.local.REPO_ROOT", workspace.asr_dir)
    run_asr(workspace, [], NO_KEYS, [])
    captured = capsys.readouterr()
    assert "whisper-small-hinglish: not trained yet, left out" in captured.out
    code, asked = run_asr(workspace, ["--engine", "whisper-small-hinglish"], NO_KEYS, [])
    assert code == asr_cli.EXIT_FAILED
    assert asked == []
    assert "ml/asr/README.md" in capsys.readouterr().err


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


def test_a_phone_run_scores_other_audio_and_leaves_no_copies(
    workspace: asr_cli.Paths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    heard: list[bytes] = []

    def listen(clip: Clip) -> str:
        heard.append(clip.path.read_bytes())
        return "do butter naan"

    monkeypatch.setattr("orderbol_evals.asr.runner.REPO_ROOT", workspace.asr_dir.parent)
    monkeypatch.setattr(asr_cli, "is_downloaded", lambda *_: True)
    monkeypatch.setattr(asr_cli, "build_engine", lambda c, *_: FakeEngine(c.id, listen))
    results = workspace.results_dir / "asr"
    for extra in ([], ["--phone"]):
        code, _ = run_asr(workspace, ["--engine", "fw-small", *extra], NO_KEYS, [])
        assert code == asr_cli.EXIT_OK
        [path] = results.glob("*.json")
        audio = json.loads(path.read_text(encoding="utf-8"))["dataset"].get("audio")
        assert (audio is not None) == bool(extra)
        path.unlink()
    assert len(heard) == 2
    assert heard[0] != heard[1]
    assert not workspace.phone_dir.exists()
    assert "Every clip was changed before it was scored: phone line" in capsys.readouterr().out


def test_dataset_problems_stop_the_run(
    workspace: asr_cli.Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    for wav in workspace.data_dir.rglob("*.wav"):
        wav.write_bytes(b"changed")
    code, _ = run_asr(workspace, ["--engine", "fw-small"], NO_KEYS, [])
    assert code == asr_cli.EXIT_FAILED
    assert "changed since it was added" in capsys.readouterr().err


def test_real_audio_never_reaches_elevenlabs_before_training_is_off(
    workspace: asr_cli.Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = read_manifest(workspace.manifest)
    rows.append(add_clip(workspace.data_dir, prompts()[1], "real", "S01"))
    write_manifest(workspace.manifest, rows)
    add_test_speaker(workspace.test_speakers, "S01")
    consent = load_consent_text(workspace.asr_dir / "CONSENT.md")
    record_consent(
        workspace.data_dir, "S01", consent, "Test Speaker", dt.datetime(2026, 12, 7, tzinfo=dt.UTC)
    )
    keys = Settings(elevenlabs_api_key="not-real", elevenlabs_training_opt_out="false")
    code, asked = run_asr(workspace, ["--engine", "elevenlabs-scribe-v3"], keys, [])
    assert code == asr_cli.EXIT_FAILED
    assert asked == []
    assert "Improve the models for everyone" in capsys.readouterr().err
    # synthetic clips only: allowed, so the run reaches the paid-run question
    code, asked = run_asr(
        workspace,
        ["--engine", "elevenlabs-scribe-v3", "--source", "synthetic"],
        keys,
        ["no"],
    )
    assert code == asr_cli.EXIT_FAILED
    assert len(asked) == 1
