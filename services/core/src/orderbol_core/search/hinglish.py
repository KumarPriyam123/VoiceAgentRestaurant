"""Hinglish text helpers shared by menu search and the ASR scorer.

Guests and speech engines write the same words in Devanagari or in Roman
letters, with no standard spelling. Search and scoring both reduce text to one
folded Roman form:

1. ``tokenize``: Unicode NFC, lower case, Devanagari digits to ASCII, apostrophes
   dropped; tokens are runs of ASCII letters/digits or of Devanagari.
2. Devanagari tokens are romanized (``romanize_word``).
3. ``fold`` removes spelling noise: ``aa/ee/oo`` -> ``a/i/u``, doubled letters,
   ``w``->``v``, ``z``->``j``, ``ph``->``f``, ``q``->``k``, ``x``->``ks``, hard/soft ``c``.
4. ``numbers_to_digits`` turns Hindi and English number words into digits.

Romanization is rule based. The output is a plain-ASCII "Hinglish" spelling
(``दाल मखनी`` -> ``daal makhnii``), not a scholarly scheme: long vowels are
doubled (``aa``, ``ii``, ``uu``) and the inherent vowel is dropped where Hindi
speakers drop it (schwa deletion), so the result lines up with how people type
Hindi in Roman letters; ``fold`` then removes the remaining differences.

Schwa deletion follows the usual right-to-left heuristic: the inherent ``a`` of
a word-final consonant is dropped (unless it closes a cluster ending in r, y or
v, as in ``मित्र`` -> ``mitra``), and a medial inherent ``a`` is dropped when a
vowel comes before it and a consonant with a vowel comes after it. Compounds can
defeat it (``रसमलाई``); aliases cover those words.

Any change to the output of these functions changes ASR scores: bump
``NORMALISER_VERSION`` in ``orderbol_evals.asr.text`` with it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

NUKTA = "\u093c"
VIRAMA = "\u094d"
ANUSVARA = "\u0902"
CHANDRABINDU = "\u0901"
VISARGA = "\u0903"
AVAGRAHA = "\u093d"
ZERO_WIDTH = {"\u200c", "\u200d"}  # ZWNJ, ZWJ

CONSONANTS: dict[str, str] = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n", "ऩ": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ऱ": "r", "ल": "l", "ळ": "l", "ऴ": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
}  # fmt: skip

# Consonant + nukta. ड़/ढ़ are written "d"/"dh", as in common Hinglish spelling
# (pakoda, tadka, thoda); the alias lexicon links the "r" spellings (pakora).
NUKTA_FORMS: dict[str, str] = {
    "क": "q", "ख": "kh", "ग": "g", "ज": "z", "ड": "d", "ढ": "dh", "फ": "f", "य": "y",
}  # fmt: skip

# Precomposed nukta letters (U+0958..U+095F) are excluded from NFC composition,
# so NFC splits them; map both forms anyway.
PRECOMPOSED_NUKTA: dict[str, str] = {
    "क़": "क", "ख़": "ख", "ग़": "ग", "ज़": "ज",
    "ड़": "ड", "ढ़": "ढ", "फ़": "फ", "य़": "य",
}  # fmt: skip

INDEPENDENT_VOWELS: dict[str, str] = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ii", "उ": "u", "ऊ": "uu", "ऋ": "ri", "ॠ": "rii",
    "ऌ": "li", "ऍ": "e", "ऎ": "e", "ए": "e", "ऐ": "ai", "ऑ": "o", "ऒ": "o", "ओ": "o", "औ": "au",
}  # fmt: skip

MATRAS: dict[str, str] = {
    "ा": "aa", "ि": "i", "ी": "ii", "ु": "u", "ू": "uu", "ृ": "ri", "ॄ": "rii", "ॢ": "li",
    "ॅ": "e", "ॆ": "e", "े": "e", "ै": "ai", "ॉ": "o", "ॊ": "o", "ो": "o", "ौ": "au",
}  # fmt: skip

DIGITS = {chr(0x0966 + n): str(n) for n in range(10)}
LABIALS = {"p", "ph", "b", "bh", "m", "f"}


def is_devanagari(ch: str) -> bool:
    return "ऀ" <= ch <= "ॿ" and ch not in ("।", "॥")


@dataclass
class _Unit:
    consonant: str  # "" for an independent vowel
    vowel: str  # "" when the vowel is suppressed (virama) or deleted
    inherent: bool  # vowel is the inherent schwa
    nasal: bool = False
    visarga: bool = False
    base: str = ""  # the Devanagari consonant, so a following nukta can modify it


def _units(word: str) -> list[_Unit]:
    units: list[_Unit] = []
    for ch in word:
        if ch in ZERO_WIDTH or ch == AVAGRAHA:
            continue
        if ch in PRECOMPOSED_NUKTA:
            units.append(_Unit(NUKTA_FORMS[PRECOMPOSED_NUKTA[ch]], "a", inherent=True))
        elif ch in CONSONANTS:
            units.append(_Unit(CONSONANTS[ch], "a", inherent=True, base=ch))
        elif ch == NUKTA:
            if units and units[-1].base in NUKTA_FORMS:
                units[-1].consonant = NUKTA_FORMS[units[-1].base]
        elif ch in MATRAS:
            if units and units[-1].consonant and units[-1].inherent:
                units[-1].vowel, units[-1].inherent = MATRAS[ch], False
            else:  # a stray matra: read it as a vowel
                units.append(_Unit("", MATRAS[ch], inherent=False))
        elif ch == VIRAMA:
            if units and units[-1].consonant:
                units[-1].vowel, units[-1].inherent = "", False
        elif ch in INDEPENDENT_VOWELS:
            units.append(_Unit("", INDEPENDENT_VOWELS[ch], inherent=False))
        elif ch in (ANUSVARA, CHANDRABINDU):
            if units:
                units[-1].nasal = True
            else:
                units.append(_Unit("", "", inherent=False, nasal=True))
        elif ch == VISARGA:
            if units:
                units[-1].visarga = True
        elif ch in DIGITS:
            units.append(_Unit(DIGITS[ch], "", inherent=False))
        # anything else (punctuation inside the word) is dropped
    return units


def _delete_schwas(units: list[_Unit]) -> None:
    n = len(units)
    if n == 0:
        return
    last = units[-1]
    if (
        n >= 2
        and last.consonant
        and last.inherent
        and not last.nasal
        and not last.visarga
        # keep it after a cluster ending in r/y/v: मित्र → mitra, but लार्ज → laarj
        and (units[-2].vowel or last.consonant not in ("r", "y", "v"))
    ):
        last.vowel = ""
    for i in range(n - 2, 0, -1):
        unit = units[i]
        if not (unit.consonant and unit.inherent and unit.vowel and not unit.nasal):
            continue
        before, after = units[i - 1], units[i + 1]
        if before.vowel and after.consonant and after.vowel:
            unit.vowel = ""


def romanize_word(word: str) -> str:
    """Romanize one Devanagari word (no spaces)."""
    units = _units(unicodedata.normalize("NFC", word))
    _delete_schwas(units)
    out: list[str] = []
    for i, unit in enumerate(units):
        out.append(unit.consonant)
        out.append(unit.vowel)
        if unit.nasal:
            nxt = units[i + 1].consonant if i + 1 < len(units) else ""
            out.append("m" if nxt in LABIALS else "n")
        if unit.visarga:
            out.append("h")
    return "".join(out)


# ---------- tokens and spelling fold ----------

_APOSTROPHES = re.compile("['`\u2019\u00b4]")
_TOKEN = re.compile("[a-z0-9]+|[\u0900-\u0963\u0966-\u097f\u200c\u200d]+")


def tokenize(text: str) -> list[str]:
    """Split text into ASCII and Devanagari tokens; everything else separates."""
    text = unicodedata.normalize("NFC", text).lower()
    text = _APOSTROPHES.sub("", text)
    text = "".join(DIGITS.get(ch, ch) for ch in text)
    return _TOKEN.findall(text)


def fold(token: str) -> str:
    """Fold a Roman token to a spelling-insensitive form."""
    t = re.sub(r"[^a-z0-9]", "", token.lower())
    if not t:
        return ""
    if t.isdigit():
        return str(int(t))
    t = t.replace("ck", "k").replace("ph", "f").replace("q", "k")
    t = t.replace("x", "ks").replace("w", "v").replace("z", "j")
    t = re.sub(r"c(?!h)(?=[eiy])", "s", t)
    t = re.sub(r"c(?!h)", "k", t)
    t = t.replace("aa", "a").replace("ee", "i").replace("ii", "i")
    t = t.replace("oo", "u").replace("uu", "u")
    t = re.sub(r"iy(?=[aeiou])", "i", t)  # chahiye / चाहिए → chahie
    return re.sub(r"(.)\1+", r"\1", t)


def skeleton(folded: str) -> str:
    """Consonant skeleton of a folded token: vowels and y removed."""
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[aeiouy]", "", folded))


def roman_form(token: str) -> str:
    """Folded Roman form of one token from ``tokenize`` (either script)."""
    return fold(romanize_word(token) if is_devanagari(token[0]) else token)


# ---------- numbers ----------

_HINDI_NUMBERS: dict[str, int] = {
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
    "chhe": 6, "chhah": 6, "che": 6, "cheh": 6, "chah": 6, "saat": 7, "aath": 8,
    "nau": 9, "das": 10, "gyarah": 11, "barah": 12,
}  # fmt: skip
_ENGLISH_UNITS = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen",
]  # fmt: skip
_ENGLISH_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]

NUMBER_WORDS: dict[str, int] = {fold(w): n for w, n in _HINDI_NUMBERS.items()}
NUMBER_WORDS.update({fold(w): n for n, w in enumerate(_ENGLISH_UNITS)})
TENS_WORDS: dict[str, int] = {fold(w): 20 + 10 * i for i, w in enumerate(_ENGLISH_TENS)}
_ENGLISH_DIGIT_WORDS: dict[str, int] = {
    fold(w): n for n, w in enumerate(_ENGLISH_UNITS) if 1 <= n <= 9
}


def numbers_to_digits(tokens: Sequence[str]) -> list[str]:
    """Replace folded number words by digits; join ``sixty five`` into ``65``."""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in TENS_WORDS:
            value = TENS_WORDS[tok]
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if nxt in _ENGLISH_DIGIT_WORDS:
                out.append(str(value + _ENGLISH_DIGIT_WORDS[nxt]))
                i += 2
                continue
            out.append(str(value))
        elif tok in NUMBER_WORDS:
            out.append(str(NUMBER_WORDS[tok]))
        else:
            out.append(tok)
        i += 1
    return out
