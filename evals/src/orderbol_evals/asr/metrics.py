"""Corpus-level ASR metrics on normalised text.

WER and CER are computed with jiwer over the whole subset (total edits / total
reference units), not averaged per utterance. CER counts the spaces between
normalised words as characters (jiwer's default). Dish-name error rate is the
share of expected dishes that alias matching did not find in the transcript.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import jiwer

from orderbol_evals.asr.dishes import DishOutcome


@dataclass(frozen=True)
class EditCounts:
    reference_units: int
    substitutions: int
    deletions: int
    insertions: int

    @property
    def errors(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def rate(self) -> float:
        return self.errors / self.reference_units if self.reference_units else 0.0


def word_edits(references: Sequence[str], hypotheses: Sequence[str]) -> EditCounts:
    """Word edits between normalised references and hypotheses (space-separated)."""
    _check(references, hypotheses)
    out = jiwer.process_words(list(references), list(hypotheses))
    ref_units = out.hits + out.substitutions + out.deletions
    return EditCounts(ref_units, out.substitutions, out.deletions, out.insertions)


def char_edits(references: Sequence[str], hypotheses: Sequence[str]) -> EditCounts:
    _check(references, hypotheses)
    out = jiwer.process_characters(list(references), list(hypotheses))
    ref_units = out.hits + out.substitutions + out.deletions
    return EditCounts(ref_units, out.substitutions, out.deletions, out.insertions)


def _check(references: Sequence[str], hypotheses: Sequence[str]) -> None:
    if len(references) != len(hypotheses):
        raise ValueError("references and hypotheses differ in length")
    if not references:
        raise ValueError("no utterances to score")
    if any(not r.strip() for r in references):
        raise ValueError("a reference is empty")


@dataclass(frozen=True)
class DishCounts:
    expected: int
    missed: int
    extra: int

    @property
    def error_rate(self) -> float:
        return self.missed / self.expected if self.expected else 0.0


def dish_counts(outcomes: Sequence[DishOutcome]) -> DishCounts:
    return DishCounts(
        expected=sum(len(o.expected) for o in outcomes),
        missed=sum(len(o.missed) for o in outcomes),
        extra=sum(len(o.extra) for o in outcomes),
    )


def percentile(values: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile (no interpolation): the smallest value with at
    least ``pct`` percent of values at or below it."""
    if not values:
        raise ValueError("no values")
    if not 0 < pct <= 100:
        raise ValueError("pct must be in (0, 100]")
    ordered = sorted(values)
    rank = math.ceil(pct / 100 * len(ordered))
    return ordered[rank - 1]
