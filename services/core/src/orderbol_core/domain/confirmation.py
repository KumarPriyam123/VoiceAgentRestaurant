"""Confirmation tokens: proof that the guest heard this exact cart read back (I3).

Format (dot separated, all fields ASCII):

    v1.<kid>.<cart_id hex>.<cart_version>.<total_paise>.<expires_at>.<signature>

``signature`` is base64url HMAC-SHA256 over everything before it, keyed by the
secret named ``kid``. Several keys can be configured at once: new tokens use the
active key, and tokens signed by any other configured key still verify until
that key is removed. That gives rotation without a flag day.

The token binds the cart version (any cart change invalidates it) and the total
(a menu price change after the read-back invalidates it).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

VERSION = "v1"
KID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
MIN_SECRET_BYTES = 32

Clock = Callable[[], float]
Reason = Literal[
    "malformed", "unknown_key", "bad_signature", "expired", "wrong_cart", "stale_version"
]


class TokenError(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason: Reason = reason


@dataclass(frozen=True, slots=True)
class TokenClaims:
    kid: str
    cart_id: UUID
    cart_version: int
    total_paise: int
    expires_at: int


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class ConfirmationSigner:
    def __init__(
        self,
        keys: Mapping[str, bytes],
        active_kid: str,
        ttl_seconds: int,
        clock: Clock = time.time,
    ) -> None:
        for kid, secret in keys.items():
            if not KID_PATTERN.match(kid):
                raise ValueError(f"invalid key id {kid!r}")
            if len(secret) < MIN_SECRET_BYTES:
                raise ValueError(f"key {kid!r} is shorter than {MIN_SECRET_BYTES} bytes")
        if active_kid not in keys:
            raise ValueError("the active key id is not among the configured keys")
        if ttl_seconds <= 0:
            raise ValueError("ttl must be positive")
        self._keys = dict(keys)
        self._active = active_kid
        self._ttl = ttl_seconds
        self._clock = clock

    def _sign(self, kid: str, body: str) -> str:
        mac = hmac.new(self._keys[kid], body.encode("ascii"), hashlib.sha256)
        return _b64(mac.digest())

    def issue(self, cart_id: UUID, cart_version: int, total_paise: int) -> tuple[str, int]:
        """Return ``(token, expires_at)`` with ``expires_at`` in Unix seconds."""
        expires_at = int(self._clock()) + self._ttl
        body = ".".join(
            (
                VERSION,
                self._active,
                cart_id.hex,
                str(cart_version),
                str(total_paise),
                str(expires_at),
            )
        )
        return f"{body}.{self._sign(self._active, body)}", expires_at

    def verify(self, token: str, *, cart_id: UUID, cart_version: int) -> TokenClaims:
        """Check signature, expiry, cart and version. The caller compares the total."""
        claims, body, signature = self._parse(token)
        if claims.kid not in self._keys:
            raise TokenError("unknown_key")
        if not hmac.compare_digest(self._sign(claims.kid, body), signature):
            raise TokenError("bad_signature")
        if self._clock() >= claims.expires_at:
            raise TokenError("expired")
        if claims.cart_id != cart_id:
            raise TokenError("wrong_cart")
        if claims.cart_version != cart_version:
            raise TokenError("stale_version")
        return claims

    @staticmethod
    def _parse(token: str) -> tuple[TokenClaims, str, str]:
        if not token.isascii() or len(token) > 512:
            raise TokenError("malformed")
        parts = token.split(".")
        if len(parts) != 7 or parts[0] != VERSION:
            raise TokenError("malformed")
        _, kid, cart_hex, version, total, expires, signature = parts
        if not all(p.isdigit() for p in (version, total, expires)):
            raise TokenError("malformed")
        try:
            cart_id = UUID(hex=cart_hex)
        except ValueError:
            raise TokenError("malformed") from None
        if cart_id.hex != cart_hex:
            raise TokenError("malformed")
        claims = TokenClaims(kid, cart_id, int(version), int(total), int(expires))
        return claims, ".".join(parts[:6]), signature


def parse_keys(spec: str) -> dict[str, bytes]:
    """Parse ``kid:secret,kid:secret`` (the ``CONFIRM_TOKEN_KEYS`` format)."""
    keys: dict[str, bytes] = {}
    for entry in spec.split(","):
        kid, sep, secret = entry.strip().partition(":")
        if not sep or not kid or not secret:
            raise ValueError("expected kid:secret entries separated by commas")
        if kid in keys:
            raise ValueError(f"duplicate key id {kid!r}")
        keys[kid] = secret.encode("utf-8")
    return keys
