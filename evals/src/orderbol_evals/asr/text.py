"""Text normalisation for ASR scoring: one Roman form for every script and spelling.

Hinglish has no standard spelling and engines answer in different scripts
(Whisper in Devanagari, Sarvam ``codemix`` in both, Sarvam ``translit`` in Roman).
Scoring raw text would count ``दाल मखनी`` against ``dal makhani`` as two errors.

Pipeline for every token, applied identically to reference and hypothesis:

1. ``tokenize``: Unicode NFC, lower case, Devanagari digits to ASCII, apostrophes
   dropped; tokens are runs of ASCII letters/digits or of Devanagari.
2. Devanagari tokens are romanized (``orderbol_core.search.hinglish``, shared with
   menu search).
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

from collections.abc import Iterable

from rapidfuzz import fuzz

from orderbol_core.search.hinglish import numbers_to_digits, roman_form, skeleton, tokenize

NORMALISER_VERSION = "1"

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
