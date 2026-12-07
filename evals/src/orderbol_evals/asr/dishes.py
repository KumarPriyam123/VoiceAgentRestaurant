"""Find menu dishes in a transcript by alias matching.

Every written form of a dish (English name, Hindi name, prompt form, aliases) is
normalised with the same ``Normaliser`` as the transcript. A form matches a
window of as many transcript tokens when ``rapidfuzz.fuzz.ratio`` of the two
strings, joined without spaces, reaches ``threshold`` (0-100). A window one
token longer or shorter must be a near-exact match (>= ``SPLIT_THRESHOLD``):
that catches ``harabhara`` for ``hara bhara`` without letting ``masala`` alone
pass for ``egg masala``. Forms shorter than ``SHORT_FORM`` characters (``chai``,
``pani``) must match exactly, since one wrong letter is most of the word
(``paneer`` is not ``paani``).

Overlapping matches are resolved greedily: higher score first, then the form
with more words, so ``chicken tikka masala`` claims its words before
``chicken tikka`` can.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from orderbol_evals.asr.text import Normaliser
from orderbol_evals.asr.vocab import Item

DEFAULT_THRESHOLD = 85.0
SPLIT_THRESHOLD = 95.0
SHORT_FORM = 6
METHOD = (
    "rapidfuzz.fuzz.ratio on space-free normalised text; same-length windows at the "
    "threshold, windows one token longer/shorter at >= 95, forms under 6 letters exact"
)


@dataclass(frozen=True)
class DishMatch:
    slug: str
    start: int  # token span in the normalised transcript, end exclusive
    end: int
    score: float
    form: str


@dataclass(frozen=True)
class _Form:
    slug: str
    tokens: int
    joined: str


class DishMatcher:
    def __init__(
        self,
        items: Iterable[Item],
        normaliser: Normaliser,
        threshold: float = DEFAULT_THRESHOLD,
    ) -> None:
        if not 0 < threshold <= 100:
            raise ValueError("threshold must be in (0, 100]")
        self.normaliser = normaliser
        self.threshold = threshold
        forms: dict[tuple[str, str], _Form] = {}
        for item in items:
            for written in item.written_forms:
                toks = normaliser.tokens(written)
                if toks:
                    joined = "".join(toks)
                    forms[(item.slug, joined)] = _Form(item.slug, len(toks), joined)
        self._forms = list(forms.values())

    def find_tokens(self, tokens: Sequence[str]) -> list[DishMatch]:
        candidates: list[tuple[float, int, int, DishMatch]] = []
        n = len(tokens)
        split = max(self.threshold, SPLIT_THRESHOLD)
        for form in self._forms:
            for width in range(max(1, form.tokens - 1), form.tokens + 2):
                needed = self.threshold if width == form.tokens else split
                if len(form.joined) < SHORT_FORM:
                    needed = 100.0
                for start in range(0, n - width + 1):
                    window = "".join(tokens[start : start + width])
                    score = fuzz.ratio(form.joined, window)
                    if score >= needed:
                        match = DishMatch(form.slug, start, start + width, score, form.joined)
                        candidates.append((score, form.tokens, len(form.joined), match))
        candidates.sort(key=lambda c: (-c[0], -c[1], -c[2], c[3].start, c[3].slug))
        taken = [False] * n
        chosen: list[DishMatch] = []
        for _, _, _, match in candidates:
            if any(taken[match.start : match.end]):
                continue
            for i in range(match.start, match.end):
                taken[i] = True
            chosen.append(match)
        return sorted(chosen, key=lambda m: m.start)

    def find(self, text: str) -> list[DishMatch]:
        return self.find_tokens(self.normaliser.tokens(text))


@dataclass(frozen=True)
class DishOutcome:
    expected: tuple[str, ...]
    found: tuple[str, ...]

    @property
    def missed(self) -> tuple[str, ...]:
        found = set(self.found)
        return tuple(d for d in self.expected if d not in found)

    @property
    def extra(self) -> tuple[str, ...]:
        expected = set(self.expected)
        return tuple(dict.fromkeys(d for d in self.found if d not in expected))


def dish_outcome(
    matcher: DishMatcher, expected: Sequence[str], hypothesis_tokens: Sequence[str]
) -> DishOutcome:
    found = tuple(m.slug for m in matcher.find_tokens(hypothesis_tokens))
    return DishOutcome(tuple(dict.fromkeys(expected)), found)
