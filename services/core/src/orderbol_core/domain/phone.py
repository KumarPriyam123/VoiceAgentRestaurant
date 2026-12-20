"""Phone normalization, keyed hashing (lookup), AES-256-GCM encryption (sending) and masking.

Every stored phone number is hashed with HMAC-SHA256 for lookup (``phone_hash``) and
encrypted with AES-256-GCM (random 96-bit nonce) for outbound WhatsApp delivery
(``phone_encrypted``). Plaintext numbers are never persisted or written to logs (I7).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from pycommon.settings import MIN_SECRET_LENGTH

_VERSION = "v1"
_NONCE_BYTES = 12
_INDIAN_10 = re.compile(r"^[6-9]\d{9}$")
_E164_DIGITS = re.compile(r"^[1-9]\d{9,14}$")


class PhoneError(ValueError):
    """Raised when a phone number cannot be normalized or decrypted."""


def normalize_phone(raw: str) -> str:
    """Return E.164 digits without a leading ``+`` (WhatsApp Cloud API format).

    Accepts Indian 10-digit mobile numbers (``9876543210``), ``0``-prefixed
    (``09876543210``), ``+91`` / ``91`` prefixed, and general E.164 numbers
    (``+15551234567`` or ``15551234567``).
    """
    cleaned = raw.strip()
    if not cleaned:
        raise PhoneError("phone number is empty")
    has_plus = cleaned.startswith("+")
    digits = re.sub(r"[\s().-]+", "", cleaned[1:] if has_plus else cleaned)
    if not digits.isdigit():
        raise PhoneError("phone number contains invalid characters")
    if not has_plus:
        if len(digits) == 10 and _INDIAN_10.match(digits):
            return f"91{digits}"
        if len(digits) == 11 and digits.startswith("0") and _INDIAN_10.match(digits[1:]):
            return f"91{digits[1:]}"
    if len(digits) == 12 and digits.startswith("91") and _INDIAN_10.match(digits[2:]):
        return digits
    if _E164_DIGITS.match(digits) and len(digits) >= 11:
        return digits
    raise PhoneError("phone number must be a valid 10-digit Indian mobile or E.164 number")


def mask_phone(digits: str) -> str:
    """Keep only the last two digits."""
    only = re.sub(r"\D", "", digits)
    if len(only) <= 2:
        return "*" * len(only)
    return "*" * (len(only) - 2) + only[-2:]


class PhoneCipher:
    """Deterministic HMAC-SHA256 hash + authenticated AES-256-GCM encryption."""

    def __init__(self, *, hash_secret: str, encryption_key: str) -> None:
        if len(hash_secret) < MIN_SECRET_LENGTH:
            raise ValueError(f"PHONE_HASH_SECRET must be at least {MIN_SECRET_LENGTH} chars")
        if len(encryption_key) < MIN_SECRET_LENGTH:
            raise ValueError(f"PHONE_ENCRYPTION_KEY must be at least {MIN_SECRET_LENGTH} chars")
        self._hash_key = hash_secret.encode("utf-8")
        # Derive a fixed 32-byte AES-256 key from the configured secret material.
        self._aes = AESGCM(hashlib.sha256(encryption_key.encode("utf-8")).digest())

    def hash(self, normalized_digits: str) -> str:
        return hmac.new(
            self._hash_key, normalized_digits.encode("ascii"), hashlib.sha256
        ).hexdigest()

    def encrypt(self, normalized_digits: str) -> str:
        nonce = os.urandom(_NONCE_BYTES)
        ciphertext = self._aes.encrypt(nonce, normalized_digits.encode("ascii"), None)
        packed = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
        return f"{_VERSION}:{packed}"

    def decrypt(self, token: str) -> str:
        prefix, sep, body = token.partition(":")
        if sep != ":" or prefix != _VERSION:
            raise PhoneError("unsupported encrypted phone version")
        try:
            raw = base64.urlsafe_b64decode(body.encode("ascii"))
            if len(raw) <= _NONCE_BYTES:
                raise PhoneError("encrypted phone payload is truncated")
            nonce, ciphertext = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
            plaintext = self._aes.decrypt(nonce, ciphertext, None)
            return plaintext.decode("ascii")
        except (ValueError, InvalidTag) as exc:
            raise PhoneError("encrypted phone payload is invalid") from exc
