"""The ASR dataset manifest: one row per audio clip, versioned in git.

Audio lives under ``ASR_DATA_DIR`` (gitignored); ``path`` is relative to it.
``sha256`` pins each clip, so a results file names exactly the audio it scored.
Real recordings come from consenting speakers with pseudonymous ids (``S01``);
synthetic clips carry ``tts-<voice>`` ids and are always reported separately (I11).
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from orderbol_evals.asr.audio import write_atomic

Source = Literal["real", "synthetic"]
SOURCES: tuple[Source, ...] = ("real", "synthetic")
FIELDS = (
    "utt_id",
    "source",
    "speaker_id",
    "prompt_id",
    "path",
    "duration_ms",
    "sha256",
    "ref_roman",
    "ref_deva",
    "dish_ids",
)
REAL_SPEAKER = re.compile(r"^S\d{2,3}$")
# speakers who agreed to training (P08); never in this manifest, only in the training one
TRAINING_SPEAKER = re.compile(r"^T\d{2,3}$")
SYNTHETIC_SPEAKER = re.compile(r"^tts-[a-z0-9_]+$")


@dataclass(frozen=True)
class Row:
    utt_id: str
    source: Source
    speaker_id: str
    prompt_id: str
    path: str  # relative to ASR_DATA_DIR, forward slashes
    duration_ms: int
    sha256: str
    ref_roman: str
    ref_deva: str
    dish_ids: tuple[str, ...]


def utt_id(speaker_id: str, prompt_id: str) -> str:
    return f"{speaker_id}-{prompt_id}"


def audio_path(source: Source, speaker_id: str, prompt_id: str) -> str:
    return f"{source}/{speaker_id}/{prompt_id}.wav"


def validate_speaker(source: Source, speaker_id: str) -> None:
    pattern = REAL_SPEAKER if source == "real" else SYNTHETIC_SPEAKER
    if not pattern.match(speaker_id):
        raise ValueError(f"bad {source} speaker id {speaker_id!r} (expected {pattern.pattern})")


def read_manifest(path: Path) -> list[Row]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError(f"{path}: header must be {','.join(FIELDS)}")
        rows = []
        for r in reader:
            source = r["source"]
            if source not in SOURCES:
                raise ValueError(f"{path}: bad source {source!r}")
            rows.append(
                Row(
                    utt_id=r["utt_id"],
                    source="real" if source == "real" else "synthetic",
                    speaker_id=r["speaker_id"],
                    prompt_id=r["prompt_id"],
                    path=r["path"],
                    duration_ms=int(r["duration_ms"]),
                    sha256=r["sha256"],
                    ref_roman=r["ref_roman"],
                    ref_deva=r["ref_deva"],
                    dish_ids=tuple(d for d in r["dish_ids"].split(";") if d),
                )
            )
    ids = [row.utt_id for row in rows]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path}: duplicate utt_id")
    return rows


def manifest_csv(rows: Iterable[Row]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(FIELDS)
    for row in sorted(rows, key=lambda r: (r.source, r.speaker_id, r.prompt_id)):
        values = asdict(row)
        values["dish_ids"] = ";".join(row.dish_ids)
        writer.writerow(values[f] for f in FIELDS)
    return buf.getvalue()


def write_manifest(path: Path, rows: Iterable[Row]) -> None:
    write_atomic(path, manifest_csv(rows).encode("utf-8"))


def upsert(rows: list[Row], row: Row) -> list[Row]:
    return [r for r in rows if r.utt_id != row.utt_id] + [row]
