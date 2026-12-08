"""Consent, recording sessions and speaker deletion (I7: consent; delete on request)."""

import datetime as dt
import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from asr_testkit import Script, add_clip, prompts, tone, vocab

from orderbol_evals.asr.config import load_engines
from orderbol_evals.asr.dataset import check_dataset
from orderbol_evals.asr.manifest import read_manifest
from orderbol_evals.asr.paths import ASR_DIR
from orderbol_evals.asr.record import Console, Session, choose_prompts
from orderbol_evals.asr.speakers import (
    ConsentText,
    consent_path,
    consent_version,
    delete_speaker,
    has_consent,
    is_retired,
    load_consent_text,
    plan_deletion,
    read_test_speakers,
    record_consent,
    tombstone_path,
)

NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.UTC)
CONSENT = ["yes", "Test Speaker", "I AGREE"]


class FakeRecorder:
    def __init__(self, takes: list[bytes]) -> None:
        self.takes = takes
        self.played: list[bytes] = []

    def record(self, wait_for_stop: Callable[[], object]) -> bytes:
        wait_for_stop()
        return self.takes.pop(0)

    def play(self, pcm: bytes) -> None:
        self.played.append(pcm)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Path]:
    speakers = tmp_path / "TEST_SPEAKERS.txt"
    shutil.copy(ASR_DIR / "TEST_SPEAKERS.txt", speakers)
    return {
        "data": tmp_path / "data",
        "manifest": tmp_path / "manifest.csv",
        "speakers": speakers,
        "raw": tmp_path / "raw",
    }


def session(env: dict[str, Path], speaker: str, script: Script, recorder: FakeRecorder) -> Session:
    return Session(
        speaker=speaker,
        data_dir=env["data"],
        manifest_path=env["manifest"],
        test_speakers_path=env["speakers"],
        prompts=list(prompts()),
        consent=load_consent_text(ASR_DIR / "CONSENT.md"),
        recorder=recorder,
        console=Console(ask=script.ask, say=script.say),
        now=lambda: NOW,
    )


def test_consent_text_is_versioned() -> None:
    consent = load_consent_text(ASR_DIR / "CONSENT.md")
    assert consent.version >= 2
    assert "18" in consent.text


PROVIDER_NAMES = {
    "openai": "OpenAI",
    "sarvam": "Sarvam",
    "elevenlabs": "ElevenLabs",
    "deepgram": "Deepgram",
    "groq": "Groq",
}


def test_consent_names_every_service_that_receives_audio() -> None:
    # adding an engine from a new provider must come with a new consent version
    text = load_consent_text(ASR_DIR / "CONSENT.md").text
    kinds = {e.kind for e in load_engines().engines} - {"faster_whisper"}
    assert kinds <= PROVIDER_NAMES.keys(), f"name new providers here: {kinds}"
    for kind in kinds:
        assert PROVIDER_NAMES[kind] in text


OLD_CONSENT = ConsentText(1, "Version: 1\n\nan older notice\n")


def test_outdated_consent_is_not_consent(tmp_path: Path) -> None:
    current = load_consent_text(ASR_DIR / "CONSENT.md")
    record_consent(tmp_path, "S01", OLD_CONSENT, "Test Speaker", NOW)
    assert consent_version(tmp_path, "S01") == 1
    assert has_consent(tmp_path, "S01")
    assert not has_consent(tmp_path, "S01", current.version)
    assert consent_version(tmp_path, "S02") is None


def test_check_flags_speakers_on_an_older_consent(env: dict[str, Path]) -> None:
    current = load_consent_text(ASR_DIR / "CONSENT.md")
    row = add_clip(env["data"], prompts()[0], "real", "S01")
    env["speakers"].write_text("S01\n", encoding="utf-8")
    record_consent(env["data"], "S01", OLD_CONSENT, "Test Speaker", NOW)
    problems = check_dataset(
        vocab(), list(prompts()), [row], env["speakers"], env["data"], current.version
    )
    assert problems == [
        f"S01: agreed to consent version 1, current is {current.version}; ask them again "
        "(scripts/record.sh --speaker S01) or delete their clips (scripts/asr.sh delete)"
    ]
    record_consent(env["data"], "S01", current, "Test Speaker", NOW)
    assert (
        check_dataset(
            vocab(), list(prompts()), [row], env["speakers"], env["data"], current.version
        )
        == []
    )


def test_session_asks_again_when_the_notice_changed(env: dict[str, Path]) -> None:
    current = load_consent_text(ASR_DIR / "CONSENT.md")
    record_consent(env["data"], "S01", OLD_CONSENT, "Test Speaker", NOW)
    script = Script(*CONSENT, "q")
    session(env, "S01", script, FakeRecorder([])).run(5)
    assert script.done
    assert any("Please read it again" in line for line in script.said)
    assert consent_version(env["data"], "S01") == current.version


def test_declining_new_consent_keeps_old_clips_out(env: dict[str, Path]) -> None:
    record_consent(env["data"], "S01", OLD_CONSENT, "Test Speaker", NOW)
    script = Script("no")
    assert session(env, "S01", script, FakeRecorder([])).run(5) == 0
    assert consent_version(env["data"], "S01") == 1
    assert any("stay out of scoring" in line for line in script.said)


def test_first_session_records_consent_and_clips(env: dict[str, Path]) -> None:
    # consent, then: record / stop / keep; record / stop / re-record / stop / keep; quit
    script = Script(*CONSENT, "", "", "", "", "", "r", "", "", "q")
    recorder = FakeRecorder([tone(1.0), tone(1.5), tone(2.0)])
    kept = session(env, "S01", script, recorder).run(5)
    assert kept == 2
    assert script.done
    record = json.loads(consent_path(env["data"], "S01").read_text(encoding="utf-8"))
    assert record["signed_name"] == "Test Speaker"
    assert record["adult_confirmed"] is True
    assert record["agreed_at"] == "2026-12-07T12:00:00+00:00"
    rows = read_manifest(env["manifest"])
    assert [(r.speaker_id, r.prompt_id, r.duration_ms) for r in rows] == [
        ("S01", prompts()[0].prompt_id, 1000),
        ("S01", prompts()[1].prompt_id, 2000),  # the re-recorded take
    ]
    assert all((env["data"] / r.path).is_file() for r in rows)
    assert read_test_speakers(env["speakers"]) == ["S01"]
    # the committed header comments survive
    assert env["speakers"].read_text(encoding="utf-8").startswith("# ")


def test_second_session_skips_consent_and_recorded_prompts(env: dict[str, Path]) -> None:
    session(env, "S01", Script(*CONSENT, "", "", "", "q"), FakeRecorder([tone(1.0)])).run(5)
    script = Script("", "", "", "q")
    session(env, "S01", script, FakeRecorder([tone(1.0)])).run(5)
    assert script.done
    assert not any("I AGREE" in q for q in script.asked)
    assert [r.prompt_id for r in read_manifest(env["manifest"])] == [
        prompts()[0].prompt_id,
        prompts()[1].prompt_id,
    ]


@pytest.mark.parametrize(
    "answers", [["no"], ["yes", ""], ["yes", "Name", "ok"]], ids=["minor", "no-name", "no-agree"]
)
def test_without_consent_nothing_is_saved(env: dict[str, Path], answers: list[str]) -> None:
    script = Script(*answers)
    assert session(env, "S01", script, FakeRecorder([])).run(5) == 0
    assert script.done
    assert not has_consent(env["data"], "S01")
    assert not env["manifest"].exists()
    assert read_test_speakers(env["speakers"]) == []


def test_bad_speaker_id_is_refused(env: dict[str, Path]) -> None:
    with pytest.raises(ValueError, match="speaker id"):
        session(env, "kumar", Script(), FakeRecorder([])).run(1)


def test_quiet_take_warns_and_play_replays(env: dict[str, Path]) -> None:
    quiet = tone(1.0, amp=0.0005)
    script = Script(*CONSENT, "", "", "p", "s", "q")
    recorder = FakeRecorder([quiet])
    assert session(env, "S01", script, recorder).run(3) == 0
    assert recorder.played == [quiet]
    assert any("too quiet" in line for line in script.said)


def test_choose_prompts_prefers_least_recorded(env: dict[str, Path], tmp_path: Path) -> None:
    session(env, "S01", Script(*CONSENT, "", "", "", "q"), FakeRecorder([tone(1.0)])).run(5)
    rows = read_manifest(env["manifest"])
    chosen = choose_prompts(list(prompts()), rows, "S02", 3)
    assert prompts()[0] not in chosen  # S01 already recorded it
    assert chosen == list(prompts()[1:4])


def test_delete_speaker_removes_everything_and_retires_the_id(env: dict[str, Path]) -> None:
    session(env, "S01", Script(*CONSENT, "", "", "", "q"), FakeRecorder([tone(1.0)])).run(5)
    session(env, "S02", Script(*CONSENT, "", "", "", "q"), FakeRecorder([tone(1.0)])).run(5)
    env["raw"].mkdir()
    raw = env["raw"] / "20261207T120000Z.jsonl"
    raw.write_text(
        json.dumps({"speaker_id": "S01", "hypothesis": "x"})
        + "\n"
        + json.dumps({"speaker_id": "S02", "hypothesis": "y"})
        + "\n",
        encoding="utf-8",
    )
    rows = read_manifest(env["manifest"])
    plan = plan_deletion("S01", env["data"], rows, env["raw"], env["speakers"])
    assert (plan.audio_files, plan.manifest_rows, plan.raw_result_lines, plan.listed) == (
        1,
        1,
        1,
        True,
    )
    assert plan.consent_record == consent_path(env["data"], "S01")
    assert not plan.empty
    assert len(plan.describe()) == 5

    delete_speaker(plan, env["data"], rows, env["manifest"], env["speakers"], NOW)

    assert not (env["data"] / "real" / "S01").exists()
    assert not has_consent(env["data"], "S01")
    assert [r.speaker_id for r in read_manifest(env["manifest"])] == ["S02"]
    assert [json.loads(x)["speaker_id"] for x in raw.read_text(encoding="utf-8").splitlines()] == [
        "S02"
    ]
    assert read_test_speakers(env["speakers"]) == ["S02"]
    stone = json.loads(tombstone_path(env["data"], "S01").read_text(encoding="utf-8"))
    assert stone == {"speaker_id": "S01", "withdrawn_at": "2026-12-07T12:00:00+00:00"}
    assert "Test Speaker" not in tombstone_path(env["data"], "S01").read_text(encoding="utf-8")
    # S02 untouched
    assert has_consent(env["data"], "S02")

    # the id is never reused
    assert is_retired(env["data"], "S01")
    script = Script()
    assert session(env, "S01", script, FakeRecorder([])).run(5) == 0
    assert any("withdrew consent" in line for line in script.said)


def test_delete_unknown_speaker_is_a_no_op(env: dict[str, Path]) -> None:
    plan = plan_deletion("S09", env["data"], [], env["raw"], env["speakers"])
    assert plan.empty
