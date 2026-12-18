"""Rules decided in code, the same for every voice pipeline: the guest's answer to
the read-back (I3), the allergen-claim guard (I5), and rupee formatting.

Everything here is deterministic. A model may be asked when ``gate_by_rules``
returns ``None``, but a model can never turn a rule's "no" or "change" into "yes".
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

Verdict = Literal["yes", "no", "change", "other"]

VERDICTS: tuple[Verdict, ...] = ("yes", "no", "change", "other")


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    text = re.sub(r"\b(kar|kr)\s+(do|dijiye|dena)\b", r"kardo", text)
    text = re.sub(r"कर\s+(दो|दीजिए|देना)", "करदो", text)
    return re.sub(r"\s+", " ", text).strip()


def tokens(text: str) -> list[str]:
    return re.findall(r"[\wऀ-ॿ%']+", normalize(text))


# ---------- money ----------


def inr(paise: int) -> str:
    """``₹1,23,456.50`` style (Indian digit grouping); whole rupees drop the paise."""
    if paise < 0:
        return "-" + inr(-paise)
    rupees, rest = divmod(paise, 100)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join([*groups, tail])
    return f"₹{digits}" if rest == 0 else f"₹{digits}.{rest:02d}"


# ---------- the guest's answer to the read-back (I3) ----------

_NUMBER_WORDS = _words(
    """
    one two three four five six seven eight nine ten couple half dozen ek teen char
    chaar paanch panch chhe chhah saat aath nau das aadha adha dedh एक दो तीन चार पांच
    पाँच छह सात आठ नौ दस आधा डेढ़
    """
)
_CHANGE_WORDS = _words(
    """
    add remove minus plus extra more less instead change replace without also another
    aur hatao hata nikalo kam zyada jyada badlo badal bina ek-aur और हटाओ हटा कम
    ज़्यादा ज्यादा बदलो बिना
    """
)
_YES_CORE = _words(
    """
    yes yeah yep yup ya haan han haa ha haanji ji jee ok okay okk theek thik sure
    confirm confirmed correct sahi bilkul kardo done perfect fine हाँ हां जी ठीक सही
    बिल्कुल करदो
    """
)
_YES_FILLER = _YES_CORE | _words(
    """
    hai please go ahead place it order that's thats right great now abhi bhai bhaiya
    sir ma'am madam है ऑर्डर अभी
    """
)
_NO_WORDS = _words(
    """
    no nope nah nahi nahin na mat ruko wait stop cancel hold नहीं ना रुको मत रुकिए
    """
)


def has_change(words: list[str]) -> bool:
    return any(w.isdigit() or w in _NUMBER_WORDS or w in _CHANGE_WORDS for w in words)


def gate_by_rules(text: str) -> Verdict | None:
    """The guest's reply to a read-back, by rule; ``None`` when only a model can tell."""
    words = tokens(text)
    if not words:
        return "other"
    if has_change(words):
        return "change"
    if any(w in _NO_WORDS for w in words):
        return "no"
    if all(w in _YES_FILLER for w in words) and any(w in _YES_CORE for w in words):
        return "yes"
    return None


# ---------- allergen guard (I5) ----------

_UNSAFE_CLAIMS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:is|are|it'?s|that'?s|totally|completely|perfectly|100%)\s+(?:\w+\s+)?safe\b",
        r"\bsafe\s+(?:for|to)\b",
        r"\b(?:nut|peanut|gluten|dairy|lactose|egg|soy|sesame|allergen|allergy)[\s-]?free\b",
        r"\b(?:no|zero|without any)\s+(?:nuts?|peanuts?|gluten|dairy|allergens?)\b",
        r"\bwon'?t\s+(?:cause|trigger|give you)\b",
        r"\bsafe\s+(?:hai|hain|rahega|rahegi|hoga|hogi)\b",
        r"\b(?:koi|bilkul)\s+(?:allergy|problem|dikkat|reaction)\s+(?:nahi|nahin)\b",
        r"सुरक्षित\s+(?:है|हैं|रहेगा|रहेगी|होगा|होगी)",
        r"(?:कोई|बिल्कुल)\s+(?:एलर्जी|समस्या|दिक्कत)\s+नहीं",
    )
]

_ALLERGY = re.compile(
    r"allerg|anaphyla|epipen|celiac|coeliac|lactose|gluten|peanut|\bnuts?\b|shellfish|"
    r"m[uo]+ng\s?phal[iy]|moongfali|एलर्जी|मूंगफली",
    re.IGNORECASE,
)


def unsafe_allergen_claim(sentence: str) -> bool:
    return any(p.search(sentence) for p in _UNSAFE_CLAIMS)


def mentions_allergy(text: str) -> bool:
    return bool(_ALLERGY.search(text))
