"""Rule-based Devanagari → Roman transliteration for Hindi words.

The output is a plain-ASCII "Hinglish" spelling (``दाल मखनी`` → ``daal makhnii``),
not a scholarly scheme: long vowels are doubled (``aa``, ``ii``, ``uu``) and the
inherent vowel is dropped where Hindi speakers drop it (schwa deletion), so the
result lines up with how people type Hindi in Roman letters. The spelling fold
in ``text.fold`` then removes the remaining differences (``aa`` → ``a`` ...).

Schwa deletion follows the usual right-to-left heuristic: the inherent ``a`` of
a word-final consonant is dropped (unless it closes a cluster ending in r, y or
v, as in ``मित्र`` → ``mitra``), and a
medial inherent ``a`` is dropped when a vowel comes before it and a consonant
with a vowel comes after it. Compounds can defeat it (``रसमलाई``); the menu
lexicon covers those words.
"""

from __future__ import annotations

import unicodedata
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
