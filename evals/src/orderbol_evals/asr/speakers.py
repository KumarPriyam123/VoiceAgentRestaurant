"""Speakers of the real test set: consent records, the test-speaker list, deletion.

Consent records (``ASR_DATA_DIR/consent/<id>.json``) are personal data and stay
out of git. ``evals/asr/TEST_SPEAKERS.txt`` (git) lists pseudonymous ids only, so
P08 can exclude them from training. Deleting a speaker removes their audio,
consent record, manifest rows, raw result lines and list entry, and leaves a
tombstone (id and date only) so the id is never reused for someone else.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from orderbol_evals.asr.audio import write_atomic
from orderbol_evals.asr.manifest import REAL_SPEAKER, TRAINING_SPEAKER, Row, write_manifest

CONSENT_USES = (
    "evaluate speech-recognition engines (OrderBol P02)",
    "send audio to OpenAI, Sarvam AI, ElevenLabs, Deepgram and Groq for transcription",
    "not used to train or fine-tune models",
)


@dataclass(frozen=True)
class ConsentText:
    version: int
    text: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


def load_consent_text(path: Path) -> ConsentText:
    text = path.read_text(encoding="utf-8")
    first = text.splitlines()[0] if text else ""
    if not first.startswith("Version: "):
        raise ValueError(f"{path}: first line must be 'Version: <n>'")
    return ConsentText(int(first.removeprefix("Version: ")), text)


def consent_path(data_dir: Path, speaker: str) -> Path:
    return data_dir / "consent" / f"{speaker}.json"


def tombstone_path(data_dir: Path, speaker: str) -> Path:
    return data_dir / "consent" / f"{speaker}.withdrawn.json"


def consent_version(data_dir: Path, speaker: str) -> int | None:
    """Version of CONSENT.md the speaker agreed to; None without a readable record."""
    path = consent_path(data_dir, speaker)
    if not path.is_file():
        return None
    try:
        version = json.loads(path.read_text(encoding="utf-8")).get("consent_version")
    except (ValueError, AttributeError):
        return None
    return version if isinstance(version, int) else None


def has_consent(data_dir: Path, speaker: str, min_version: int = 1) -> bool:
    """The speaker agreed to CONSENT.md version ``min_version`` or later.

    A new version (for example, a new transcription service) needs fresh
    consent before their recordings are used again.
    """
    version = consent_version(data_dir, speaker)
    return version is not None and version >= min_version


def is_retired(data_dir: Path, speaker: str) -> bool:
    return tombstone_path(data_dir, speaker).is_file()


def record_consent(
    data_dir: Path,
    speaker: str,
    consent: ConsentText,
    signed_name: str,
    now: dt.datetime,
    uses: tuple[str, ...] = CONSENT_USES,
) -> Path:
    path = consent_path(data_dir, speaker)
    record = {
        "speaker_id": speaker,
        "consent_version": consent.version,
        "consent_sha256": consent.sha256,
        "agreed_at": now.astimezone(dt.UTC).isoformat(timespec="seconds"),
        "signed_name": signed_name,
        "adult_confirmed": True,
        "uses": list(uses),
    }
    write_atomic(path, (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return path


# ---------- TEST_SPEAKERS.txt ----------


def read_test_speakers(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]


def _write_test_speakers(path: Path, speakers: list[str]) -> None:
    header = (
        [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("#")]
        if path.exists()
        else []
    )
    body = sorted(set(speakers))
    write_atomic(path, ("\n".join([*header, *body]) + "\n").encode("utf-8"))


def add_test_speaker(path: Path, speaker: str) -> None:
    speakers = read_test_speakers(path)
    if speaker not in speakers:
        _write_test_speakers(path, [*speakers, speaker])


def remove_test_speaker(path: Path, speaker: str) -> None:
    speakers = read_test_speakers(path)
    if speaker in speakers:
        _write_test_speakers(path, [s for s in speakers if s != speaker])


# ---------- deletion ----------


@dataclass
class DeletionPlan:
    speaker: str
    audio_dirs: list[Path] = field(default_factory=list)
    audio_files: int = 0
    consent_record: Path | None = None
    manifest_rows: int = 0
    raw_result_lines: int = 0
    raw_files: list[Path] = field(default_factory=list)
    listed: bool = False

    @property
    def empty(self) -> bool:
        return not (
            self.audio_files
            or self.consent_record
            or self.manifest_rows
            or self.raw_result_lines
            or self.listed
        )

    def describe(self) -> list[str]:
        return [
            f"{self.audio_files} audio file(s) in "
            f"{', '.join(str(d) for d in self.audio_dirs) or '-'}",
            f"consent record: {self.consent_record or 'none'}",
            f"{self.manifest_rows} manifest row(s)",
            f"{self.raw_result_lines} line(s) in {len(self.raw_files)} raw result file(s)",
            f"TEST_SPEAKERS.txt entry: {'yes' if self.listed else 'no'}",
        ]


def _raw_lines_for(path: Path, speaker: str) -> int:
    count = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and json.loads(line).get("speaker_id") == speaker:
            count += 1
    return count


def plan_deletion(
    speaker: str, data_dir: Path, rows: list[Row], raw_dir: Path, test_speakers: Path
) -> DeletionPlan:
    plan = DeletionPlan(speaker)
    for source in ("real", "synthetic"):
        d = data_dir / source / speaker
        if d.is_dir():
            plan.audio_dirs.append(d)
            plan.audio_files += sum(1 for p in d.rglob("*") if p.is_file())
    if consent_path(data_dir, speaker).is_file():
        plan.consent_record = consent_path(data_dir, speaker)
    plan.manifest_rows = sum(1 for r in rows if r.speaker_id == speaker)
    if raw_dir.is_dir():
        for raw in sorted(raw_dir.rglob("*.jsonl")):
            n = _raw_lines_for(raw, speaker)
            if n:
                plan.raw_files.append(raw)
                plan.raw_result_lines += n
    plan.listed = speaker in read_test_speakers(test_speakers)
    return plan


def delete_speaker(
    plan: DeletionPlan,
    data_dir: Path,
    rows: list[Row],
    manifest_path: Path,
    test_speakers: Path,
    now: dt.datetime,
) -> list[Row]:
    speaker = plan.speaker
    for d in plan.audio_dirs:
        shutil.rmtree(d)
    if plan.consent_record is not None:
        plan.consent_record.unlink()
    remaining = [r for r in rows if r.speaker_id != speaker]
    if len(remaining) != len(rows):
        write_manifest(manifest_path, remaining)
    for raw in plan.raw_files:
        kept = [
            line
            for line in raw.read_text(encoding="utf-8").splitlines()
            if line.strip() and json.loads(line).get("speaker_id") != speaker
        ]
        write_atomic(raw, "".join(f"{line}\n" for line in kept).encode("utf-8"))
    remove_test_speaker(test_speakers, speaker)
    if REAL_SPEAKER.match(speaker) or TRAINING_SPEAKER.match(speaker):
        stone = {
            "speaker_id": speaker,
            "withdrawn_at": now.astimezone(dt.UTC).isoformat(timespec="seconds"),
        }
        write_atomic(tombstone_path(data_dir, speaker), (json.dumps(stone) + "\n").encode("utf-8"))
    return remaining
