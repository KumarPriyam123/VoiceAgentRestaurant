"""Normaliser: script choice and spelling noise never count as errors (P02 DoD)."""

import pytest
from asr_testkit import prompts, vocab

from orderbol_evals.asr.metrics import char_edits, word_edits
from orderbol_evals.asr.text import fold, numbers_to_digits, tokenize
from orderbol_evals.asr.translit import romanize_word

ROMAN = "do paneer butter masala aur do mutton seekh kabab dena"
DEVA = "दो पनीर बटर मसाला और दो मटन सीख कबाब देना"


def test_same_sentence_in_devanagari_and_roman_scores_zero_errors() -> None:
    norm = vocab().normaliser
    ref, hyp = norm.text(ROMAN), norm.text(DEVA)
    assert ref == hyp
    assert word_edits([ref], [hyp]).errors == 0
    assert char_edits([ref], [hyp]).errors == 0


def test_every_prompt_scores_zero_errors_across_scripts() -> None:
    norm = vocab().normaliser
    refs = [norm.text(p.text_roman) for p in prompts()]
    hyps = [norm.text(p.text_deva) for p in prompts()]
    assert word_edits(refs, hyps).errors == 0
    assert char_edits(refs, hyps).errors == 0


@pytest.mark.parametrize(
    ("variant", "standard"),
    [
        ("Paneer Butter Masala!", "paneer butter masala"),
        ("panir batar masala", "paneer butter masala"),
        ("chiken tikka", "chicken tikka"),
        ("kebab", "kabab"),
        ("kadhai paneer", "kadai paneer"),
        ("biriani", "biryani"),
        ("2 naan", "do naan"),
        ("२ नान", "two naan"),
        ("Chicken 65", "chicken sixty five"),
    ],
)
def test_spelling_variants_normalise_alike(variant: str, standard: str) -> None:
    norm = vocab().normaliser
    assert norm.tokens(variant) == norm.tokens(standard)


@pytest.mark.parametrize(
    ("a", "b"),
    [("meat", "mutton"), ("dal", "dil"), ("half", "full"), ("paneer", "pani"), ("salt", "salted")],
)
def test_different_words_stay_different(a: str, b: str) -> None:
    norm = vocab().normaliser
    assert norm.tokens(a) != norm.tokens(b)


def test_a_wrong_dish_still_costs_a_word() -> None:
    norm = vocab().normaliser
    edits = word_edits([norm.text("ek paneer tikka")], [norm.text("ek chicken tikka")])
    assert (edits.substitutions, edits.reference_units) == (1, 3)


@pytest.mark.parametrize(
    ("word", "roman"),
    [
        ("पनीर", "paniir"),
        ("मसाला", "masaalaa"),
        ("मखनी", "makhnii"),
        ("चिकन", "chikan"),
        ("टिक्का", "tikkaa"),
        ("कड़ाही", "kadaahii"),
        ("हाफ़", "haaf"),
        ("चाहिए", "chaahie"),
        ("जामुन", "jaamun"),
        ("संतरा", "santraa"),
        ("तंदूरी", "tanduurii"),
        ("लार्ज", "laarj"),
        ("प्लीज़", "pliiz"),
        ("झींगा", "jhiingaa"),
    ],
)
def test_romanizer(word: str, roman: str) -> None:
    assert romanize_word(word) == roman


def test_tokenize_and_fold() -> None:
    assert tokenize("Ek  Chai, 2 SAMOSE!") == ["ek", "chai", "2", "samose"]
    assert tokenize("don't") == ["dont"]
    assert fold("paneer") == fold("panir")
    assert fold("cheese") != fold("chai")


def test_numbers_to_digits() -> None:
    def digits(text: str) -> list[str]:
        return numbers_to_digits([fold(t) for t in text.split()])

    assert digits("ek chai") == ["1", "chai"]
    assert digits("sixty five") == ["65"]
    assert digits("twenty") == ["20"]
    assert digits("teen naan") == ["3", fold("naan")]
    assert digits("chaar samose") == ["4", fold("samose")]


def test_hindi_and_english_number_words_never_collide_after_folding() -> None:
    from orderbol_evals.asr import text

    hindi = {fold(w): n for w, n in text._HINDI_NUMBERS.items()}
    english = {fold(w): n for n, w in enumerate(text._ENGLISH_UNITS)}
    english |= {fold(w): 20 + 10 * i for i, w in enumerate(text._ENGLISH_TENS)}
    clashes = {w for w in hindi.keys() & english.keys() if hindi[w] != english[w]}
    assert clashes == set()
