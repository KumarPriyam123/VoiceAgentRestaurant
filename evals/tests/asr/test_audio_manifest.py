from pathlib import Path

import numpy as np
import pytest
from asr_testkit import add_clip, prompts, tone

from orderbol_evals.asr.audio import (
    AudioFormatError,
    levels,
    pcm_frames,
    require_dataset_format,
    wav_bytes,
)
from orderbol_evals.asr.manifest import (
    manifest_csv,
    read_manifest,
    upsert,
    validate_speaker,
    write_manifest,
)
from orderbol_evals.asr.resample import resample_pcm16
from orderbol_evals.asr.runner import verify_audio


def test_wav_round_trip() -> None:
    pcm = tone(0.5)
    data = wav_bytes(pcm)
    info = require_dataset_format(data)
    assert (info.sample_rate, info.channels, info.duration_ms) == (16000, 1, 500)
    assert pcm_frames(data) == pcm


def test_wrong_rate_is_rejected() -> None:
    with pytest.raises(AudioFormatError, match="16000 Hz"):
        require_dataset_format(wav_bytes(tone(0.1), sample_rate=44100))
    with pytest.raises(AudioFormatError):
        require_dataset_format(b"not a wav")


def test_levels_flag_bad_takes() -> None:
    assert levels(tone(1.0, amp=0.3)).problems(1000) == []
    assert "too quiet (check the microphone)" in levels(tone(1.0, amp=0.001)).problems(1000)
    assert "too short" in levels(tone(0.3)).problems(300)
    sine = np.frombuffer(tone(1.0, amp=1.0), dtype="<i2").astype(np.int32)
    clipped = np.clip(sine * 2, -32768, 32767).astype("<i2").tobytes()
    assert any("clipping" in x for x in levels(clipped).problems(1000))
    assert levels(b"").rms_dbfs == -120.0


def test_resample_keeps_a_tone_and_its_length() -> None:
    src = tone(1.0, freq=440, rate=48000)
    out = resample_pcm16(src, 48000, 16000)
    samples = np.frombuffer(out, dtype="<i2").astype(np.float64)
    assert len(samples) == 16000
    spectrum = np.abs(np.fft.rfft(samples))
    assert abs(int(np.argmax(spectrum)) - 440) <= 1  # 1 Hz bins over one second
    assert resample_pcm16(src, 16000, 16000) == src


def test_resample_removes_content_above_the_new_nyquist() -> None:
    src = tone(1.0, freq=12000, rate=48000)  # above 8 kHz: must not alias into the band
    out = np.frombuffer(resample_pcm16(src, 48000, 16000), dtype="<i2").astype(np.float64)
    rms_in = np.sqrt(np.mean(np.frombuffer(src, dtype="<i2").astype(np.float64) ** 2))
    rms_out = np.sqrt(np.mean(out[200:-200] ** 2))
    assert rms_out < 0.05 * rms_in


def test_manifest_round_trip(tmp_path: Path) -> None:
    p = prompts()
    rows = [
        add_clip(tmp_path, p[0], "real", "S01"),
        add_clip(tmp_path, p[1], "synthetic", "tts-kavya_hi_conversational"),
    ]
    path = tmp_path / "manifest.csv"
    write_manifest(path, rows)
    back = read_manifest(path)
    assert sorted(back, key=lambda r: r.utt_id) == sorted(rows, key=lambda r: r.utt_id)
    assert path.read_bytes().count(b"\r") == 0
    assert verify_audio(back, tmp_path) == []


def test_manifest_upsert_replaces_by_utt_id(tmp_path: Path) -> None:
    p = prompts()
    first = add_clip(tmp_path, p[0], "real", "S01", tone(1.0))
    second = add_clip(tmp_path, p[0], "real", "S01", tone(2.0))
    rows = upsert(upsert([], first), second)
    assert rows == [second]


def test_manifest_rejects_duplicates_and_bad_headers(tmp_path: Path) -> None:
    row = add_clip(tmp_path, prompts()[0], "real", "S01")
    text = manifest_csv([row])
    dup = tmp_path / "dup.csv"
    dup.write_text(text + text.splitlines()[1] + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        read_manifest(dup)
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="header"):
        read_manifest(bad)
    assert read_manifest(tmp_path / "missing.csv") == []


def test_speaker_ids() -> None:
    validate_speaker("real", "S01")
    validate_speaker("synthetic", "tts-kavya_hi_conversational")
    for source, speaker in [("real", "kumar"), ("real", "tts-x"), ("synthetic", "S01")]:
        with pytest.raises(ValueError, match="speaker id"):
            validate_speaker(source, speaker)  # type: ignore[arg-type]


def test_verify_audio_finds_changed_and_missing_clips(tmp_path: Path) -> None:
    p = prompts()
    changed = add_clip(tmp_path, p[0], "real", "S01")
    missing = add_clip(tmp_path, p[1], "real", "S01")
    (tmp_path / changed.path).write_bytes(wav_bytes(tone(0.2)))
    (tmp_path / missing.path).unlink()
    problems = verify_audio([changed, missing], tmp_path)
    assert any("changed" in x for x in problems)
    assert any("missing" in x for x in problems)
