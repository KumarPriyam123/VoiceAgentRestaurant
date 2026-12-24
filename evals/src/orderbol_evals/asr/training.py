"""Training data for the project's own speech model (P08), and proof that it is fair.

Collects clips from the sources in ``ml/asr/data.yaml`` into two lists, one to train on
and one to choose the best checkpoint with, and refuses to write them if anything from
P02's test set is among them: a test speaker, a test sentence or a test recording. A
source without a licence that allows training is refused as well.

What the model learns to write is the reference text, cleaned but not normalised. The
normal form of P02 is made for scoring: it turns every "do" into "2", so a model trained
on it would hear "bhej do" (send it) as an order for two.
"""

from __future__ import annotations

import csv
import hashlib
import json
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from orderbol_evals.asr.audio import sha256_bytes, wav_info, write_atomic
from orderbol_evals.asr.manifest import TRAINING_SPEAKER, Row, read_manifest
from orderbol_evals.asr.paths import REPO_ROOT
from orderbol_evals.asr.prompts import Prompt, PromptGenerator
from orderbol_evals.asr.text import Normaliser
from orderbol_evals.asr.vocab import Templates, Vocabulary

TRAINING_DIR = REPO_ROOT / "ml" / "asr"
DEFAULT_TRAINING_DATA = REPO_ROOT / "data" / "asr-train"

# Licences under which a source may be used to train a model. "consent" is a speaker's
# agreement to ml/asr/CONSENT_TRAINING.md. Non-commercial and no-derivatives licences
# are left out on purpose.
ACCEPTED_LICENCES = frozenset({"CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0", "Apache-2.0", "consent"})

Split = Literal["train", "validation"]


class TrainingDataError(ValueError):
    pass


# ---------- data.yaml ----------


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Name = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]*$", max_length=40)]


class Voices(_Model):
    model: str
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    licence: str
    names: list[Name] = Field(min_length=1)


class Corpus(_Model):
    id: Name
    kind: Literal["kaldi", "fleurs"]
    licence: str
    source: AnyHttpUrl
    revision: str | None = None
    max_hours: Annotated[float, Field(gt=0)]


class TrainingConfig(_Model):
    version: int
    seed: int
    sentences: Templates
    voices: Voices
    corpora: list[Corpus]
    validation_share: Annotated[float, Field(gt=0, lt=0.5)]
    min_seconds: Annotated[float, Field(gt=0)]
    max_seconds: Annotated[float, Field(gt=0, le=30)]

    @model_validator(mode="after")
    def _licences_allow_training(self) -> TrainingConfig:
        for name, licence in [
            (self.voices.model, self.voices.licence),
            *((c.id, c.licence) for c in self.corpora),
        ]:
            if licence not in ACCEPTED_LICENCES:
                raise ValueError(f"{name}: licence {licence!r} is not accepted for training")
        if len({c.id for c in self.corpora}) != len(self.corpora):
            raise ValueError("data.yaml: duplicate corpus id")
        return self


def load_config(path: Path = TRAINING_DIR / "data.yaml") -> TrainingConfig:
    return TrainingConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


# ---------- sentences ----------


def training_sentences(
    vocab: Vocabulary, cfg: TrainingConfig, test_prompts: Iterable[Prompt]
) -> list[Prompt]:
    """Order sentences for training, none of which says the same as a test prompt."""
    norm = vocab.normaliser
    taken = {norm.text(p.text_roman) for p in test_prompts}
    source = Vocabulary(vocab.menu, vocab.spoken, vocab.curated, cfg.sentences)
    out: list[Prompt] = []
    for prompt in PromptGenerator(source).generate():
        said = norm.text(prompt.text_roman)
        if said in taken:
            continue
        taken.add(said)
        out.append(replace(prompt, prompt_id=f"t{prompt.prompt_id[1:]}"))
    return out


# ---------- clips ----------


@dataclass(frozen=True)
class Clip:
    id: str
    source: str  # corpus id, "own" or "synthetic"
    licence: str
    speaker: str | None  # None: the corpus does not say
    audio: str  # relative to the training data folder, forward slashes
    start_ms: int
    end_ms: int
    text: str
    split: Split = "train"

    @property
    def seconds(self) -> float:
        return (self.end_ms - self.start_ms) / 1000


def clean_text(text: str) -> str:
    """The words as spoken: one Unicode form, lower case, no punctuation. Both scripts stay."""
    kept = [
        ch if unicodedata.category(ch)[0] in "LMN" else " "
        for ch in unicodedata.normalize("NFC", text).lower()
        if ch not in "\u200b\u200c\u200d\ufeff'\u2019"  # joiners and apostrophes: no gap
    ]
    return " ".join("".join(kept).split())


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def own_clips(rows: Sequence[Row], data_dir: Path) -> list[Clip]:
    """Recordings of speakers who agreed to training."""
    for row in rows:
        if not TRAINING_SPEAKER.match(row.speaker_id):
            raise TrainingDataError(f"{row.utt_id}: not a training speaker (expected T01, T02, …)")
        if not (data_dir / row.path).is_file():
            raise TrainingDataError(f"{row.utt_id}: {row.path} is missing")
    return [
        Clip(
            r.utt_id,
            "own",
            "consent",
            r.speaker_id,
            r.path,
            0,
            r.duration_ms,
            clean_text(r.ref_deva),
        )
        for r in rows
    ]


def synthetic_clips(sentences: Sequence[Prompt], voices: Voices, data_dir: Path) -> list[Clip]:
    """What ``ml/asr/synthesize.py`` has made so far: synthetic/tts-<voice>/<sentence>.wav"""
    out = []
    for voice in voices.names:
        speaker = f"tts-{voice}"
        for s in sentences:
            path = data_dir / "synthetic" / speaker / f"{s.prompt_id}.wav"
            if path.is_file():
                length = wav_info(path.read_bytes()).duration_ms
                out.append(
                    Clip(
                        f"{speaker}-{s.prompt_id}",
                        "synthetic",
                        voices.licence,
                        speaker,
                        _rel(path, data_dir),
                        0,
                        length,
                        clean_text(s.text_deva),
                    )
                )
    return out


def _table(path: Path) -> list[list[str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.split(maxsplit=1) for line in lines if line.strip()]


def kaldi_clips(corpus: Corpus, data_dir: Path) -> list[Clip]:
    """A Kaldi data folder: long recordings, cut by ``segments``, written out in ``text``."""
    root = data_dir / corpus.id
    found = sorted(root.rglob("segments"))
    if len(found) != 1:
        raise TrainingDataError(
            f"{corpus.id}: expected one 'segments' file below {root}, found {len(found)} "
            "(unpack the training archive only)"
        )
    folder = found[0].parent
    texts = {row[0]: row[1] for row in _table(folder / "text") if len(row) == 2}
    spoken_by = folder / "utt2spk"
    speakers = {r[0]: r[1] for r in _table(spoken_by)} if spoken_by.is_file() else {}
    audio = {p.stem: p for p in root.rglob("*.wav")}
    out = []
    for utt, rest in _table(found[0]):
        recording, start, end = rest.split()
        if utt not in texts or recording not in audio:
            continue
        out.append(
            Clip(
                f"{corpus.id}-{utt}",
                corpus.id,
                corpus.licence,
                f"{corpus.id}-{speakers.get(utt, recording)}",
                _rel(audio[recording], data_dir),
                round(float(start) * 1000),
                round(float(end) * 1000),
                clean_text(texts[utt]),
            )
        )
    return out


def fleurs_clips(corpus: Corpus, data_dir: Path) -> list[Clip]:
    """FLEURS: ``train.tsv`` next to the unpacked ``train/`` folder. It names no speakers."""
    root = data_dir / corpus.id
    with (root / "train.tsv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh, delimiter="\t", quoting=csv.QUOTE_NONE))
    audio = {p.name: p for p in root.rglob("*.wav")}
    return [
        Clip(
            f"{corpus.id}-{Path(file).stem}",
            corpus.id,
            corpus.licence,
            None,
            _rel(audio[file], data_dir),
            0,
            int(samples) * 1000 // 16_000,
            clean_text(raw),
        )
        for _, file, raw, _, _, samples, _ in rows
        if file in audio
    ]


READERS = {"kaldi": kaldi_clips, "fleurs": fleurs_clips}


# ---------- selection ----------


def _order(seed: int, key: str) -> str:
    """A shuffled order that is the same on every machine and does not move when clips are added."""
    return hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()


def usable(clips: Iterable[Clip], cfg: TrainingConfig) -> list[Clip]:
    return [c for c in clips if c.text and cfg.min_seconds <= c.seconds <= cfg.max_seconds]


def limit_hours(clips: Sequence[Clip], hours: float, seed: int) -> list[Clip]:
    left = hours * 3600
    kept = []
    for clip in sorted(clips, key=lambda c: _order(seed, c.id)):
        if clip.seconds <= left:
            kept.append(clip)
            left -= clip.seconds
    return kept


def split_by_speaker(clips: Sequence[Clip], share: float, seed: int) -> list[Clip]:
    """Give whole speakers of every source to validation, so that it measures new voices.

    Clips without a known speaker, and sources with a single one, only train.
    """
    by_source: dict[str, set[str]] = defaultdict(set)
    for c in clips:
        if c.speaker is not None:
            by_source[c.source].add(c.speaker)
    held: set[str] = set()
    for speakers in by_source.values():
        if len(speakers) > 1:
            count = max(1, round(share * len(speakers)))
            held |= set(sorted(speakers, key=lambda s: _order(seed, s))[:count])
    return [replace(c, split="validation" if c.speaker in held else "train") for c in clips]


# ---------- leakage ----------


@dataclass(frozen=True)
class Leakage:
    """What training and test data have in common. Everything has to be zero."""

    speakers: list[str]
    sentences: list[str]
    recordings: list[str]
    split_speakers: list[str]  # in training and in validation

    @property
    def problems(self) -> list[str]:
        named = {
            "test speaker(s) in the training data": self.speakers,
            "clip(s) that say a test sentence": self.sentences,
            "test recording(s) in the training data": self.recordings,
            "speaker(s) both in training and in validation": self.split_speakers,
        }
        return [f"{len(v)} {k}: {', '.join(v[:5])}" for k, v in named.items() if v]


def said_in_test_set(
    norm: Normaliser, prompts: Iterable[Prompt], rows: Iterable[Row]
) -> frozenset[str]:
    texts = [t for p in prompts for t in (p.text_roman, p.text_deva)]
    texts += [t for r in rows for t in (r.ref_roman, r.ref_deva)]
    return frozenset(norm.text(t) for t in texts)


def find_leakage(
    clips: Sequence[Clip],
    test_rows: Sequence[Row],
    test_speakers: Iterable[str],
    said_in_test: frozenset[str],
    norm: Normaliser,
    data_dir: Path,
) -> Leakage:
    speakers = {c.speaker for c in clips if c.speaker is not None}
    known = {r.speaker_id for r in test_rows} | set(test_speakers)
    test_audio = {r.sha256 for r in test_rows}
    # only our own clips can be a test recording; the open corpora are long files
    ours = [c for c in clips if c.source in ("own", "synthetic")]
    sides: dict[str, set[str]] = defaultdict(set)
    for c in clips:
        if c.speaker is not None:
            sides[c.speaker].add(c.split)
    return Leakage(
        speakers=sorted(speakers & known),
        sentences=[c.id for c in clips if norm.text(c.text) in said_in_test],
        recordings=[
            c.id for c in ours if sha256_bytes((data_dir / c.audio).read_bytes()) in test_audio
        ],
        split_speakers=sorted(s for s, found in sides.items() if len(found) > 1),
    )


# ---------- the prepared set ----------


def collect(
    cfg: TrainingConfig,
    sentences: Sequence[Prompt],
    said_in_test: frozenset[str],
    norm: Normaliser,
    data_dir: Path,
) -> list[Clip]:
    """Every usable clip that is there, already split. A source that is absent is skipped."""
    manifest = data_dir / "manifest.csv"
    clips = usable(own_clips(read_manifest(manifest), data_dir), cfg)
    clips += usable(synthetic_clips(sentences, cfg.voices, data_dir), cfg)
    for corpus in cfg.corpora:
        if (data_dir / corpus.id).is_dir():
            # an open corpus may happen to contain a test sentence ("ek naan"): leave it out
            found = [
                c
                for c in usable(READERS[corpus.kind](corpus, data_dir), cfg)
                if norm.text(c.text) not in said_in_test
            ]
            clips += limit_hours(found, corpus.max_hours, cfg.seed)
    return split_by_speaker(clips, cfg.validation_share, cfg.seed)


def summary(clips: Sequence[Clip], files: Mapping[str, Path]) -> dict[str, object]:
    """What went in, for the model card. Contains no names, texts or speaker ids."""
    sources = {}
    for source in sorted({c.source for c in clips}):
        mine = [c for c in clips if c.source == source]
        sources[source] = {
            "licence": mine[0].licence,
            "speakers": len({c.speaker for c in mine if c.speaker is not None}) or None,
            "clips": dict(Counter(c.split for c in mine)),
            "hours": round(sum(c.seconds for c in mine) / 3600, 2),
        }
    return {
        "sources": sources,
        "files": {k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in files.items()},
    }


def write_prepared(clips: Sequence[Clip], facts: Mapping[str, object], out: Path) -> None:
    for split in ("train", "validation"):
        lines = [json.dumps(asdict(c), ensure_ascii=False) for c in clips if c.split == split]
        write_atomic(out / f"{split}.jsonl", "".join(f"{line}\n" for line in lines).encode())
    write_atomic(out / "summary.json", (json.dumps(facts, indent=2) + "\n").encode())


def read_prepared(out: Path) -> list[Clip]:
    return [
        Clip(**json.loads(line))
        for split in ("train", "validation")
        for line in (out / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()
    ]
