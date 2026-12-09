"""Query and menu text in one folded Roman form, for lexical matching.

``fold_tokens`` reads either script: ``पनीर टिक्का`` and ``paneer tikka`` both
become ``["panir", "tika"]``. ``content_tokens`` then drops words that carry no
dish meaning in an order ("mujhe", "chahiye", "please") and small quantities, so
"ek butter chicken please" and "butter chicken" match a name the same way.
Menu names and aliases go through the same two steps, so both sides agree.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from orderbol_core.search.hinglish import fold, numbers_to_digits, roman_form, tokenize

# Order words with no dish meaning, Hindi and English, written as people type
# them. Folded at import so every spelling the fold joins is covered.
_FILLER_WORDS = """
mujhe muje humein hamein hame hum main mai mera meri mere hamara hamare apna
chahiye chaiye chahie chahiye dena dedo de dijiye dijie dijiyega dena lena lelo
lao lana laana karo karna kar kardo kijiye bhejo bhej mangwa mangwana mangao
please plz pls bhaiya bhaia bhai bhayya ji sir madam boss yaar
kuch koi kya hai hain ho hoga tha thi the ka ki ke ko se me mein par pe
aur or ya and with for a an the i want wanna give get me some something any
can could would like need have has order ordering also bhi bas sirf only just
wala wali wale vala vali vale sath saath liye lie liya liyi waala
plate plates piece pieces pc pcs glass glasses bowl katori
half full regular large small bada badi chota choti size
""".split()  # noqa: SIM905 (a readable word list)
FILLERS: frozenset[str] = frozenset(f for f in (fold(w) for w in _FILLER_WORDS) if f)

# Quantities up to this are order counts, not part of a dish name ("chicken 65").
MAX_QUANTITY = 20


def fold_tokens(text: str) -> list[str]:
    """Folded Roman tokens of ``text`` in either script; number words become digits."""
    folded = [f for f in (roman_form(t) for t in tokenize(text)) if f]
    return numbers_to_digits(folded)


def is_quantity(token: str) -> bool:
    return token.isdigit() and int(token) <= MAX_QUANTITY


def content_tokens(tokens: Sequence[str], drop: Iterable[int] = ()) -> list[str]:
    """Tokens that can name a dish: no fillers, no quantities, none of ``drop``."""
    dropped = set(drop)
    return [
        t
        for i, t in enumerate(tokens)
        if i not in dropped and t not in FILLERS and not is_quantity(t)
    ]


def match_form(text: str) -> str:
    """The form names, aliases and queries are compared in (space-joined)."""
    return " ".join(content_tokens(fold_tokens(text)))
