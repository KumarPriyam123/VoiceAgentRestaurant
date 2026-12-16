"""Dish-name error rate on hand-made cases (P02 DoD)."""

import pytest
from asr_testkit import vocab

from orderbol_evals.asr.dishes import DishMatcher, DishOutcome, dish_outcome
from orderbol_evals.asr.metrics import dish_counts


@pytest.fixture(scope="module")
def matcher() -> DishMatcher:
    return DishMatcher(vocab().items, vocab().normaliser)


def found(matcher: DishMatcher, text: str) -> list[str]:
    return [m.slug for m in matcher.find(text)]


@pytest.mark.parametrize(
    ("transcript", "dishes"),
    [
        # exact English name, and the same in Devanagari
        ("do paneer butter masala dena", ["paneer-butter-masala"]),
        ("दो पनीर बटर मसाला देना", ["paneer-butter-masala"]),
        # menu aliases and transcription spellings
        ("ek panir makhni aur do butter nan", ["paneer-butter-masala", "butter-naan"]),
        ("kadhai paneer", ["kadai-paneer"]),
        ("ek sada chawal", ["steamed-rice"]),
        # misspelt by one letter: fuzzy match within the threshold
        ("do panner tikka", ["paneer-tikka"]),
        # a word split differently: near-exact across one extra or missing token
        ("teen harabhara kabab", ["hara-bhara-kabab"]),
        # the longer dish claims its words first
        ("mujhe chicken tikka masala chahiye", ["chicken-tikka-masala"]),
        ("mujhe chicken tikka chahiye", ["chicken-tikka"]),
        # nothing on the menu
        ("kuch nahi chahiye bas bill de do", []),
    ],
)
def test_dishes_found(matcher: DishMatcher, transcript: str, dishes: list[str]) -> None:
    assert found(matcher, transcript) == dishes


def test_short_forms_must_match_exactly(matcher: DishMatcher) -> None:
    # "chai" and "pani" are under six letters: one wrong letter is a different word
    assert found(matcher, "ek chai") == ["masala-chai"]
    assert found(matcher, "ek chaa") == []
    assert "mineral-water" not in found(matcher, "ek paneer")


def test_wrong_dish_counts_as_missed(matcher: DishMatcher) -> None:
    norm = vocab().normaliser
    outcome = dish_outcome(matcher, ["paneer-tikka"], norm.tokens("ek chicken tikka"))
    assert outcome.missed == ("paneer-tikka",)
    assert outcome.extra == ("chicken-tikka",)


def test_dropped_dish_counts_as_missed(matcher: DishMatcher) -> None:
    norm = vocab().normaliser
    outcome = dish_outcome(
        matcher, ["dal-makhani", "jeera-rice"], norm.tokens("ek dal makhani aur ek")
    )
    assert outcome.missed == ("jeera-rice",)
    assert outcome.extra == ()


def test_empty_transcript_misses_everything(matcher: DishMatcher) -> None:
    outcome = dish_outcome(matcher, ["kheer", "phirni"], [])
    assert outcome.missed == ("kheer", "phirni")


def test_dish_error_rate() -> None:
    counts = dish_counts(
        [
            DishOutcome(("a", "b"), ("a",)),  # one missed
            DishOutcome(("c",), ("c", "x")),  # extra does not count as missed
            DishOutcome((), ("y",)),
        ]
    )
    assert (counts.expected, counts.missed, counts.extra) == (3, 1, 2)
    assert counts.error_rate == pytest.approx(1 / 3)


def test_threshold_is_validated() -> None:
    with pytest.raises(ValueError, match="threshold"):
        DishMatcher(vocab().items, vocab().normaliser, threshold=0)
