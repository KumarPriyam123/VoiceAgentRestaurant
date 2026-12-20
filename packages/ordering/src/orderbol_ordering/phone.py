"""Spoken and typed Indian mobile number extraction + digit read-back for WhatsApp consent.

Deterministic rules only: voice calls extract a 10-digit Indian mobile number from
digits or English/Hindi/Devanagari digit words, then read the digits back in two
clear groups before saving anything (P09, I7).
"""

from __future__ import annotations

import re
import unicodedata

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

_DIGIT_WORDS: dict[str, str] = {
    "0": "0",
    "zero": "0",
    "oh": "0",
    "o": "0",
    "shunya": "0",
    "sunya": "0",
    "शून्य": "0",
    "जीरो": "0",
    "1": "1",
    "one": "1",
    "ek": "1",
    "एक": "1",
    "2": "2",
    "two": "2",
    "do": "2",
    "दो": "2",
    "3": "3",
    "three": "3",
    "teen": "3",
    "तीन": "3",
    "4": "4",
    "four": "4",
    "char": "4",
    "chaar": "4",
    "चार": "4",
    "5": "5",
    "five": "5",
    "panch": "5",
    "paanch": "5",
    "पांच": "5",
    "पाँच": "5",
    "6": "6",
    "six": "6",
    "che": "6",
    "chhe": "6",
    "chhah": "6",
    "छह": "6",
    "छे": "6",
    "7": "7",
    "seven": "7",
    "sat": "7",
    "saat": "7",
    "सात": "7",
    "8": "8",
    "eight": "8",
    "ath": "8",
    "aath": "8",
    "आठ": "8",
    "9": "9",
    "nine": "9",
    "nau": "9",
    "नौ": "9",
}

_MULTIPLIERS: dict[str, int] = {
    "double": 2,
    "triple": 3,
    "डबल": 2,
    "ट्रिपल": 3,
}

_INDIAN_10 = re.compile(r"^[6-9]\d{9}$")
_WHATSAPP_RE = re.compile(
    r"\b(?:whatsapp|whats\s*app|payment\s*link|pay\s*link|confirmation\s*link)\b|व्हाट्सएप|वाट्सएप",
    re.IGNORECASE,
)


def _to_indian_12(digits: str) -> str | None:
    if len(digits) == 10 and _INDIAN_10.match(digits):
        return f"91{digits}"
    if len(digits) == 11 and digits.startswith("0") and _INDIAN_10.match(digits[1:]):
        return f"91{digits[1:]}"
    if len(digits) == 12 and digits.startswith("91") and _INDIAN_10.match(digits[2:]):
        return digits
    return None


def extract_phone_digits(text: str) -> str | None:
    """Extract an Indian mobile number (``91XXXXXXXXXX``) from spoken/typed Hinglish text."""
    norm = unicodedata.normalize("NFC", text).translate(_DEVANAGARI_DIGITS).lower()
    raw_tokens = re.findall(r"[0-9]+|[a-zऀ-ॿ]+", norm)

    # Collect contiguous digit-bearing sequences (allowing filler separators like "plus" / "dash").
    stream: list[str] = []
    repeat = 1
    for tok in raw_tokens:
        if tok in _MULTIPLIERS:
            repeat = _MULTIPLIERS[tok]
            continue
        if tok.isdigit():
            if repeat > 1 and len(tok) == 1:
                stream.append(tok * repeat)
            else:
                stream.append(tok)
            repeat = 1
            continue
        mapped = _DIGIT_WORDS.get(tok)
        if mapped is not None:
            stream.append(mapped * repeat)
            repeat = 1
            continue
        repeat = 1

    joined = "".join(stream)
    direct = _to_indian_12(joined)
    if direct is not None:
        return direct
    # If the utterance also contained a dish quantity (e.g. "2 naan aur mera number 9876543210"),
    # look for a trailing 10-12 digit Indian mobile number.
    for size in (12, 11, 10):
        if len(joined) >= size:
            candidate = _to_indian_12(joined[-size:])
            if candidate is not None:
                return candidate
    return None


def spoken_digits(normalized_12: str) -> str:
    """Format a 12-digit ``91XXXXXXXXXX`` number in clear groups for TTS read-back."""
    ten = normalized_12[-10:]
    return f"{' '.join(ten[:5])}, {' '.join(ten[5:])}"


def wants_whatsapp(text: str) -> bool:
    return bool(_WHATSAPP_RE.search(text))
