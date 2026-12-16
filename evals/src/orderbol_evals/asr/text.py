"""Text normalisation for ASR scoring: one Roman form for every script and spelling.

Hinglish has no standard spelling and engines answer in different scripts
(Whisper in Devanagari, Sarvam ``codemix`` in both, Sarvam ``translit`` in Roman).
Scoring raw text would count ``दाल मखनी`` against ``dal makhani`` as two errors.

Pipeline for every token, applied identically to reference and hypothesis:

1. ``tokenize``: Unicode NFC, lower case, Devanagari digits to ASCII, apostrophes
   dropped; tokens are runs of ASCII letters/digits or of Devanagari.
2. Devanagari tokens are romanized (``translit.romanize_word``).
3. ``fold`` removes spelling noise: ``aa/ee/oo`` → ``a/i/u``, doubled letters,
   ``w``→``v``, ``z``→``j``, ``ph``→``f``, ``q``→``k``, ``x``→``ks``, hard/soft ``c``.
4. Number words (Hindi and English) become digits; ``sixty five`` → ``65``.
5. ``Lexicon.canonical`` maps a token to its equivalence class, built from the
   menu's parallel English/Hindi names, its aliases and a reviewed word list
   (``evals/asr/lexicon.yaml``), so ``बटर`` and ``butter`` meet.

Equivalences only ever join spellings of the same word, never different words,
and are the same for every engine. ``NORMALISER_VERSION`` goes into every
results file; change it whenever the output of ``Normaliser.tokens`` can change.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence

from rapidfuzz import fuzz

from orderbol_evals.asr.translit import DIGITS, is_devanagari, romanize_word

NORMALISER_VERSION = "1"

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


# ---------- equivalence lexicon ----------


def is_transliteration_pair(roman: str, romanized: str) -> bool:
    """Guard for a Roman word aligned with a romanized Devanagari word.

    Accepts ``butter``/``बटर`` (``buter``/``batar``) and rejects translations
    (``butter``/``ऊपर``). Both arguments are folded.
    """
    if not roman or not romanized or roman[0] != romanized[0]:
        return False
    if roman == romanized:
        return True
    if roman.startswith(romanized) or romanized.startswith(roman):
        return False  # mixed / मिक्स: an inflection, not a spelling
    return (
        fuzz.ratio(skeleton(roman), skeleton(romanized)) >= 75 or fuzz.ratio(roman, romanized) >= 70
    )


def is_spelling_variant(a: str, b: str) -> bool:
    """Guard for two Roman spellings aligned in a menu name and its alias.

    Stricter than ``is_transliteration_pair`` so ``meat`` never joins ``mutton``,
    and an English inflection (``salt``/``salted``, ``prawn``/``prawns``) is not a
    spelling variant.
    """
    if not a or not b or a[0] != b[0]:
        return False
    if a == b:
        return True
    if a.startswith(b) or b.startswith(a):
        return False
    return fuzz.ratio(a, b) >= 75


class Lexicon:
    """Union-find over folded tokens. ``canonical`` returns a class representative.

    Preferred tokens (menu English names, prompt words) win as representatives,
    so normalised text stays readable; the choice never changes a score.
    """

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self._preferred: set[str] = set()
        self._canonical: dict[str, str] | None = None

    def _find(self, token: str) -> str:
        parent = self._parent.setdefault(token, token)
        if parent != token:
            parent = self._find(parent)
            self._parent[token] = parent
        return parent

    def prefer(self, tokens: Iterable[str]) -> None:
        for token in tokens:
            if token and not token.isdigit():
                self._preferred.add(token)
                self._find(token)
        self._canonical = None

    def union(self, a: str, b: str) -> None:
        if not a or not b or a.isdigit() or b.isdigit():
            return
        root_a, root_b = self._find(a), self._find(b)
        if root_a != root_b:
            self._parent[root_b] = root_a
        self._canonical = None

    def classes(self) -> list[list[str]]:
        groups: dict[str, list[str]] = {}
        for token in list(self._parent):
            groups.setdefault(self._find(token), []).append(token)
        return [sorted(g) for g in groups.values()]

    def canonical(self, token: str) -> str:
        if self._canonical is None:
            canonical: dict[str, str] = {}
            for group in self.classes():
                rep = min(group, key=lambda t: (t not in self._preferred, len(t), t))
                canonical.update(dict.fromkeys(group, rep))
            self._canonical = canonical
        return self._canonical.get(token, token)


class Normaliser:
    """Turns any transcript or reference into canonical Roman tokens."""

    version = NORMALISER_VERSION

    def __init__(self, lexicon: Lexicon) -> None:
        self.lexicon = lexicon

    def tokens(self, text: str) -> list[str]:
        folded = [f for f in (roman_form(t) for t in tokenize(text)) if f]
        return [t if t.isdigit() else self.lexicon.canonical(t) for t in numbers_to_digits(folded)]

    def text(self, text: str) -> str:
        return " ".join(self.tokens(text))
