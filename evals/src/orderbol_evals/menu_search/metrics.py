"""Scores for menu search and resolve (pure functions, no database)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

K = 5


def recall_at(ranked: Sequence[str], relevant: Sequence[str], k: int = K) -> float | None:
    """|relevant ∩ top k| / min(|relevant|, k); None when nothing is relevant."""
    if not relevant:
        return None
    hits = len(set(ranked[:k]) & set(relevant))
    return hits / min(len(set(relevant)), k)


def reciprocal_rank(ranked: Sequence[str], relevant: Sequence[str], k: int = K) -> float | None:
    if not relevant:
        return None
    wanted = set(relevant)
    for i, slug in enumerate(ranked[:k], start=1):
        if slug in wanted:
            return 1.0 / i
    return 0.0


def mean(values: Sequence[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


# Resolve outcomes, worst first. A confident wrong match is the one that puts a
# dish the guest did not ask for in the cart; the others make the agent ask.
WRONG_MATCH = "wrong_match"
NO_MATCH = "no_match"
AMBIGUOUS_WITHOUT = "ambiguous_without_expected"
AMBIGUOUS_WITH = "ambiguous_with_expected"
CORRECT_MATCH = "correct_match"
OUTCOMES = (CORRECT_MATCH, AMBIGUOUS_WITH, AMBIGUOUS_WITHOUT, NO_MATCH, WRONG_MATCH)


def resolve_outcome(status: str, candidates: Sequence[str], expected: str) -> str:
    if status == "matched":
        return CORRECT_MATCH if candidates[:1] == [expected] else WRONG_MATCH
    if status == "ambiguous":
        return AMBIGUOUS_WITH if expected in candidates else AMBIGUOUS_WITHOUT
    return NO_MATCH


@dataclass(frozen=True)
class ResolveScore:
    n: int
    outcomes: dict[str, int]
    top1: float  # first candidate is the expected dish, whatever the status
    usable: float  # matched correctly, or ambiguous with the dish among the choices

    @property
    def wrong_match_rate(self) -> float:
        return self.outcomes[WRONG_MATCH] / self.n if self.n else 0.0


def score_resolve(rows: Sequence[tuple[str, Sequence[str], str]]) -> ResolveScore:
    """rows: (status, candidate slugs, expected slug)."""
    outcomes = dict.fromkeys(OUTCOMES, 0)
    top1 = 0
    for status, candidates, expected in rows:
        outcomes[resolve_outcome(status, candidates, expected)] += 1
        top1 += bool(candidates) and candidates[0] == expected
    n = len(rows)
    usable = outcomes[CORRECT_MATCH] + outcomes[AMBIGUOUS_WITH]
    return ResolveScore(n, outcomes, top1 / n if n else 0.0, usable / n if n else 0.0)
