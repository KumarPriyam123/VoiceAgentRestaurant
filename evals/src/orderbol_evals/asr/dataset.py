"""Consistency checks over the versioned ASR dataset (``orderbol-eval asr check``)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from orderbol_evals.asr.manifest import Row, validate_speaker
from orderbol_evals.asr.prompts import Prompt
from orderbol_evals.asr.runner import verify_audio
from orderbol_evals.asr.speakers import consent_version, read_test_speakers
from orderbol_evals.asr.vocab import Vocabulary


def check_dataset(
    vocab: Vocabulary,
    prompts: Sequence[Prompt],
    rows: Sequence[Row],
    test_speakers_path: Path,
    data_dir: Path | None,
    required_consent: int = 1,
) -> list[str]:
    """Problems found; empty means consistent. ``data_dir=None`` skips audio and
    consent checks (CI has neither). Every real speaker must have agreed to
    CONSENT.md version ``required_consent`` or later."""
    problems: list[str] = []
    by_id = {p.prompt_id: p for p in prompts}
    norm = vocab.normaliser
    slugs = {i.slug for i in vocab.items}
    for p in prompts:
        if norm.tokens(p.text_roman) != norm.tokens(p.text_deva):
            problems.append(f"prompt {p.prompt_id}: Roman and Devanagari normalise differently")
        unknown = [d for d in p.dish_ids if d not in slugs]
        if unknown:
            problems.append(f"prompt {p.prompt_id}: unknown dishes {unknown}")
    listed = set(read_test_speakers(test_speakers_path))
    real_speakers = {r.speaker_id for r in rows if r.source == "real"}
    for row in rows:
        try:
            validate_speaker(row.source, row.speaker_id)
        except ValueError as exc:
            problems.append(f"{row.utt_id}: {exc}")
        prompt = by_id.get(row.prompt_id)
        if prompt is None:
            problems.append(f"{row.utt_id}: unknown prompt {row.prompt_id}")
        elif (row.ref_roman, row.ref_deva, row.dish_ids) != (
            prompt.text_roman,
            prompt.text_deva,
            prompt.dish_ids,
        ):
            problems.append(f"{row.utt_id}: references differ from prompts.csv")
        if not row.path.startswith(f"{row.source}/{row.speaker_id}/"):
            problems.append(
                f"{row.utt_id}: path {row.path} is outside {row.source}/{row.speaker_id}/"
            )
    for speaker in sorted(real_speakers - listed):
        problems.append(f"{speaker} has real recordings but is not in TEST_SPEAKERS.txt")
    if data_dir is not None:
        for speaker in sorted(real_speakers):
            agreed = consent_version(data_dir, speaker)
            if agreed is None:
                problems.append(f"{speaker}: no consent record")
            elif agreed < required_consent:
                problems.append(
                    f"{speaker}: agreed to consent version {agreed}, current is "
                    f"{required_consent}; ask them again (scripts/record.sh --speaker "
                    f"{speaker}) or delete their clips (scripts/asr.sh delete)"
                )
        problems += verify_audio(rows, data_dir)
    return problems
