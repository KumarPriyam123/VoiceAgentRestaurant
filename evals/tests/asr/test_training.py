"""Training data of the speech model (P08).

Failure mode guarded against: a good result that only shows that the model had heard the
test before, or data whose licence forbids training on it.
"""

import argparse
import dataclasses
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
import yaml
from asr_testkit import tone, vocab
from pydantic import ValidationError

from orderbol_evals.asr.audio import sha256_bytes, wav_bytes
from orderbol_evals.asr.augment import Augmentation, add_noise, augment, babble, change_speed
from orderbol_evals.asr.manifest import Row, write_manifest
from orderbol_evals.asr.paths import ASR_DIR
from orderbol_evals.asr.prompts import Prompt, prompts_csv, read_prompts
from orderbol_evals.asr.telephone import mulaw_decode, mulaw_encode, phone_pcm16
from orderbol_evals.asr.training import (
    TRAINING_DIR,
    Clip,
    TrainingConfig,
    clean_text,
    find_leakage,
    load_config,
    said_in_test_set,
    split_by_speaker,
    training_sentences,
)
from orderbol_evals.asr.training_cli import Files, dispatch
from orderbol_evals.cli import build_parser

CFG = load_config()
TEST_PROMPTS = read_prompts(ASR_DIR / "prompts.csv")


def clip(n: int, speaker: str | None, text: str = "दो नान", source: str = "corpus") -> Clip:
    return Clip(f"{source}-{n}", source, "CC-BY-4.0", speaker, f"{n}.wav", 0, 2000, text)


# ---------- sentences ----------


def test_no_training_sentence_says_what_a_test_sentence_says() -> None:
    norm = vocab().normaliser
    made = training_sentences(vocab(), CFG, TEST_PROMPTS)
    said = said_in_test_set(norm, TEST_PROMPTS, [])
    assert len(made) > 500
    assert not {norm.text(s.text_roman) for s in made} & said
    assert not {norm.text(s.text_deva) for s in made} & said
    assert {d for s in made for d in s.dish_ids} == {i.slug for i in vocab().items}


def test_a_training_sentence_that_is_a_test_sentence_is_dropped() -> None:
    made = training_sentences(vocab(), CFG, TEST_PROMPTS)
    as_test = dataclasses.replace(made[0], prompt_id="p999")
    again = training_sentences(vocab(), CFG, [*TEST_PROMPTS, as_test])
    assert made[0].text_roman not in [s.text_roman for s in again]


def test_versioned_sentences_are_up_to_date() -> None:
    made = prompts_csv(training_sentences(vocab(), CFG, TEST_PROMPTS))
    assert (TRAINING_DIR / "sentences.csv").read_text(encoding="utf-8") == made


def test_training_text_keeps_the_words_that_scoring_folds_together() -> None:
    # "do" is both "two" and "give"; the normal form of P02 writes 2 for either
    assert vocab().normaliser.text("naan bhej do") == "nan bhej 2"
    assert clean_text("Naan bhej do!") == "naan bhej do"
    assert clean_text("  दो नान, भेज दो। ") == "दो नान भेज दो"
    assert clean_text("Chef's पनीर\u200d 65") == "chefs पनीर 65"
    assert clean_text("?!") == ""


# ---------- licences ----------


def test_every_source_has_a_licence_that_allows_training() -> None:
    raw = yaml.safe_load((TRAINING_DIR / "data.yaml").read_text(encoding="utf-8"))
    raw["corpora"][0]["licence"] = "CC-BY-NC-4.0"
    with pytest.raises(ValidationError, match="not accepted for training"):
        TrainingConfig.model_validate(raw)


def test_no_synthetic_voice_comes_from_a_service_that_forbids_training() -> None:
    assert "sarvam" not in CFG.voices.model.lower()
    test_voices = set(yaml.safe_load((ASR_DIR / "synthetic.yaml").read_text("utf-8"))["voices"])
    assert not test_voices & set(CFG.voices.names)


# ---------- split and leakage ----------


def test_validation_gets_whole_speakers_and_unknown_ones_only_train() -> None:
    clips = [clip(n, f"s{n % 20}") for n in range(200)] + [clip(n, None) for n in range(200, 210)]
    clips += [clip(n, "alone", source="own") for n in range(3)]
    split = split_by_speaker(clips, 0.1, seed=1)
    held = {c.speaker for c in split if c.split == "validation"}
    assert len(held) == 2
    assert not held & {c.speaker for c in split if c.split == "train"}
    assert not held & {None, "alone"}
    assert split == split_by_speaker(clips, 0.1, seed=1)


@pytest.fixture
def row_of_test_set(tmp_path: Path) -> Row:
    audio = wav_bytes(tone(1.0))
    (tmp_path / "copied.wav").write_bytes(audio)
    (tmp_path / "other.wav").write_bytes(wav_bytes(tone(1.5)))
    p = TEST_PROMPTS[0]
    said = (p.text_roman, p.text_deva, p.dish_ids)
    return Row("S01-p001", "real", "S01", "p001", "x.wav", 1000, sha256_bytes(audio), *said)


def test_leakage_is_found_whatever_its_form(tmp_path: Path, row_of_test_set: Row) -> None:
    norm = vocab().normaliser
    said = said_in_test_set(norm, TEST_PROMPTS, [row_of_test_set])
    fair = Clip("ok", "own", "consent", "T01", "other.wav", 0, 1500, "नान है क्या")
    leaks = [
        dataclasses.replace(fair, id="speaker", speaker="S01"),
        dataclasses.replace(fair, id="listed", speaker="S02"),
        # the same words in the other script and with other punctuation
        dataclasses.replace(fair, id="sentence", text=clean_text(TEST_PROMPTS[5].text_deva)),
        dataclasses.replace(fair, id="recording", audio="copied.wav"),
        dataclasses.replace(fair, id="both", split="validation"),
    ]

    def find(*clips: Clip) -> list[str]:
        return find_leakage(clips, [row_of_test_set], ["S02"], said, norm, tmp_path).problems

    assert find(fair) == []
    for leak in leaks:
        assert len(find(fair, leak)) == 1, leak.id


# ---------- the command line, on small copies of the real layouts ----------


@pytest.fixture
def files(tmp_path: Path) -> Files:
    data = tmp_path / "data"
    f = Files(data=data)
    wav = wav_bytes(tone(2.0))
    # MUCS: Kaldi files next to long recordings
    kaldi = data / "mucs-hi-en" / "train" / "transcripts"
    kaldi.mkdir(parents=True)
    segments, texts = [], []
    for r in range(4):
        (data / "mucs-hi-en" / "train" / f"rec{r}.wav").write_bytes(wav)
        segments.append(f"rec{r}_0 rec{r} 0.10 1.90")
        texts.append(f"rec{r}_0 इस tutorial में SAMPLE {r} देखें")
    segments.append("rec0_1 rec0 0.00 0.20")  # too short
    texts.append("rec0_1 हाँ")
    segments.append("rec0_2 rec0 0.00 1.50")  # happens to be a test sentence
    texts.append(f"rec0_2 {TEST_PROMPTS[1].text_deva}")
    (kaldi / "segments").write_text("\n".join(segments) + "\n", "utf-8")
    (kaldi / "text").write_text("\n".join(texts) + "\n", "utf-8")
    # FLEURS: seven columns, no speaker
    fleurs = data / "fleurs-hi"
    (fleurs / "train").mkdir(parents=True)
    (fleurs / "train" / "77.wav").write_bytes(wav)
    row = ["1", "77.wav", 'भाषा "आसान" है', "भाषा आसान है", "भ ा |", "32000", "MALE"]
    (fleurs / "train.tsv").write_text("\t".join(row) + "\n", "utf-8")
    # our own recordings, and one synthetic voice that has said two sentences
    sentences = read_prompts(f.sentences)
    write_manifest(f.manifest, [own_row(data, "T01", sentences[0], wav)])
    voice = data / "synthetic" / f"tts-{CFG.voices.names[0]}"
    voice.mkdir(parents=True)
    for s in sentences[:2]:
        (voice / f"{s.prompt_id}.wav").write_bytes(wav)
    return f


def own_row(data: Path, speaker: str, said: Prompt, wav: bytes) -> Row:
    path = data / "real" / speaker / f"{said.prompt_id}.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(wav)
    return Row(
        f"{speaker}-{said.prompt_id}",
        "real",
        speaker,
        said.prompt_id,
        path.relative_to(data).as_posix(),
        2000,
        sha256_bytes(wav),
        said.text_roman,
        said.text_deva,
        said.dish_ids,
    )


def run(files: Files, *argv: str, answers: tuple[str, ...] = ()) -> int:
    args: argparse.Namespace = build_parser().parse_args(["asr-train", *argv])
    replies = iter(answers)
    return dispatch(args, ask=lambda _: next(replies), files=files)


def test_prepare_reads_every_source_and_writes_a_fair_split(files: Files) -> None:
    assert run(files, "prepare") == 0
    rows = {
        split: [
            json.loads(line)
            for line in (files.prepared / f"{split}.jsonl").read_text("utf-8").splitlines()
        ]
        for split in ("train", "validation")
    }
    everything = rows["train"] + rows["validation"]
    assert {r["source"] for r in everything} == {"own", "synthetic", "mucs-hi-en", "fleurs-hi"}
    assert len(everything) == 1 + 2 + 4 + 1  # neither the short clip nor the test sentence
    assert [r["source"] for r in rows["validation"]] == ["mucs-hi-en"]
    cut = next(r for r in everything if r["id"] == "mucs-hi-en-rec2_0")
    assert (cut["start_ms"], cut["end_ms"]) == (100, 1900)
    assert cut["text"] == "इस tutorial में sample 2 देखें"
    facts = json.loads((files.prepared / "summary.json").read_text("utf-8"))
    assert facts["sources"]["own"]["licence"] == "consent"
    assert "T01" not in json.dumps(facts)
    assert run(files, "leakage") == 0


def test_prepare_refuses_a_test_speaker(files: Files, capsys: pytest.CaptureFixture[str]) -> None:
    said = read_prompts(files.sentences)[3]
    write_manifest(files.manifest, [own_row(files.data, "S01", said, wav_bytes(tone(2.0)))])
    assert run(files, "prepare") == 1
    assert "not a training speaker" in capsys.readouterr().err
    assert not files.prepared.exists()


def test_leakage_check_notices_a_test_set_that_grew_later(files: Files, tmp_path: Path) -> None:
    assert run(files, "prepare") == 0
    later = tmp_path / "asr"
    shutil.copytree(ASR_DIR, later)
    text = (later / "prompts.csv").read_text("utf-8")
    first = read_prompts(files.sentences)[0]
    new = f'p201,x,"{first.text_roman}","{first.text_deva}",{";".join(first.dish_ids)}\n'
    (later / "prompts.csv").write_text(text + new, "utf-8")
    assert run(Files(data=files.data, test=later), "leakage") == 1


def test_someone_who_recorded_for_the_test_cannot_record_for_training(
    files: Files, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(files, "record", "--speaker", "S01") == 2
    assert run(files, "record", "--speaker", "T02", answers=("yes",)) == 1
    assert "no longer be fair" in capsys.readouterr().err


def test_deleting_a_speaker_removes_the_prepared_lists_too(files: Files) -> None:
    assert run(files, "prepare") == 0
    assert run(files, "delete", "--speaker", "T01", answers=("no",)) == 1
    assert (files.data / "real" / "T01").is_dir()
    assert run(files, "delete", "--speaker", "T01", answers=("T01",)) == 0
    assert not (files.data / "real" / "T01").exists()
    assert list(files.prepared.iterdir()) == []
    assert (files.data / "consent" / "T01.withdrawn.json").is_file()
    assert run(files, "leakage") == 2


# ---------- sound ----------


def test_mulaw_matches_the_standard() -> None:
    # ITU-T G.711: silence is 0xFF, the loudest samples are 0x80 and 0x00
    samples = np.array([0, 32767, -32768], dtype=np.int16)
    assert mulaw_encode(samples).tolist() == [0xFF, 0x80, 0x00]
    assert mulaw_decode(np.array([0xFF, 0x80, 0x00], dtype=np.uint8)).tolist() == [0, 32124, -32124]
    codes = np.arange(256, dtype=np.uint8)
    again = mulaw_encode(mulaw_decode(codes))
    assert np.array_equal(np.delete(again, 0x7F), np.delete(codes, 0x7F))  # 0x7F is minus zero


def level(pcm: bytes) -> float:
    return float(np.sqrt(np.mean(np.frombuffer(pcm, "<i2").astype(float) ** 2)))


def sine(hz: float) -> bytes:
    t = np.arange(16_000) / 16_000
    return bytes((8000 * np.sin(2 * np.pi * hz * t)).astype("<i2").tobytes())


@pytest.mark.parametrize(("hz", "heard"), [(1000, True), (3000, True), (100, False), (6000, False)])
def test_a_phone_line_passes_only_its_band(hz: float, heard: bool) -> None:
    after = phone_pcm16(sine(hz))
    assert len(after) == len(sine(hz))
    ratio = level(after) / level(sine(hz))
    assert 0.8 < ratio < 1.2 if heard else ratio < 0.05


def test_phone_audio_of_odd_lengths() -> None:
    for frames in (0, 1, 7, 100, 12_345):
        assert len(phone_pcm16(b"\x10\x00" * frames)) == 2 * frames


def test_augmentation_changes_what_it_says() -> None:
    rng = np.random.default_rng(1)
    speech = np.frombuffer(sine(500), "<i2").astype(np.float32) / 32768
    other = np.frombuffer(sine(900), "<i2").astype(np.float32) / 32768
    assert len(change_speed(speech, 1.1)) == round(16_000 / 1.1)
    noise = babble([other, other[:4000]], len(speech), rng)
    added = add_noise(speech, noise, 10.0) - speech
    snr = 20 * np.log10(np.sqrt(np.mean(speech**2)) / np.sqrt(np.mean(added**2)))
    assert snr == pytest.approx(10.0, abs=0.1)
    loud = add_noise(speech * 4, noise, 0.0)
    assert float(np.abs(loud).max()) <= 1.0
    never = Augmentation(speed_share=0, noise_share=0, phone_share=0)
    assert augment(speech, [other], rng, never) is speech
    always = Augmentation(speed_share=1, noise_share=1, phone_share=1)
    out = augment(speech, [other], rng, always)
    assert out.dtype == np.float32
    assert np.isfinite(out).all()
