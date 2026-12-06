"""Confirmation tokens: signature, expiry, binding to cart/version, key rotation."""

import uuid

import pytest

from orderbol_core.domain.confirmation import ConfirmationSigner, TokenError, parse_keys

K1 = b"a" * 32
K2 = b"b" * 32
CART = uuid.UUID("11111111-2222-3333-4444-555555555555")


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def signer(
    clock: Clock, keys: dict[str, bytes] | None = None, active: str = "k1"
) -> ConfirmationSigner:
    return ConfirmationSigner(keys or {"k1": K1}, active, 300, clock)


def test_roundtrip_returns_claims() -> None:
    clock = Clock()
    token, expires_at = signer(clock).issue(CART, 4, 90300)
    claims = signer(clock).verify(token, cart_id=CART, cart_version=4)
    assert (claims.cart_id, claims.cart_version, claims.total_paise) == (CART, 4, 90300)
    assert expires_at == claims.expires_at == int(clock.now) + 300


def test_valid_until_ttl_then_expired() -> None:
    clock = Clock()
    s = signer(clock)
    token, _ = s.issue(CART, 1, 100)
    clock.now += 299.9
    s.verify(token, cart_id=CART, cart_version=1)
    clock.now += 0.1
    with pytest.raises(TokenError) as err:
        s.verify(token, cart_id=CART, cart_version=1)
    assert err.value.reason == "expired"


@pytest.mark.parametrize(
    ("cart", "version", "reason"),
    [(uuid.uuid4(), 1, "wrong_cart"), (CART, 2, "stale_version")],
)
def test_bound_to_cart_and_version(cart: uuid.UUID, version: int, reason: str) -> None:
    s = signer(Clock())
    token, _ = s.issue(CART, 1, 100)
    with pytest.raises(TokenError) as err:
        s.verify(token, cart_id=cart, cart_version=version)
    assert err.value.reason == reason


def _tamper(token: str, index: int, value: str) -> str:
    parts = token.split(".")
    parts[index] = value
    return ".".join(parts)


@pytest.mark.parametrize(
    ("index", "value"),
    [(3, "2"), (4, "1"), (5, "9999999999")],  # version, total, expiry
)
def test_tampered_fields_fail_signature(index: int, value: str) -> None:
    s = signer(Clock())
    token, _ = s.issue(CART, 1, 100)
    with pytest.raises(TokenError) as err:
        s.verify(_tamper(token, index, value), cart_id=CART, cart_version=1)
    assert err.value.reason == "bad_signature"


def test_token_from_other_secret_rejected() -> None:
    clock = Clock()
    token, _ = signer(clock, {"k1": K2}).issue(CART, 1, 100)
    with pytest.raises(TokenError) as err:
        signer(clock).verify(token, cart_id=CART, cart_version=1)
    assert err.value.reason == "bad_signature"


@pytest.mark.parametrize(
    "token",
    [
        "",
        "garbage",
        "v2.k1.x.1.1.1.sig",
        "v1.k1.notahex.1.1.1.sig",
        "v1.k1." + "0" * 32 + ".-1.1.1.s",
        "v1.k1.ü",
    ],
)
def test_malformed_tokens(token: str) -> None:
    with pytest.raises(TokenError) as err:
        signer(Clock()).verify(token, cart_id=CART, cart_version=1)
    assert err.value.reason == "malformed"


def test_rotation_old_key_verifies_until_removed() -> None:
    clock = Clock()
    old_token, _ = signer(clock).issue(CART, 1, 100)
    rotated = signer(clock, {"k1": K1, "k2": K2}, active="k2")
    new_token, _ = rotated.issue(CART, 1, 100)
    assert new_token.split(".")[1] == "k2"
    rotated.verify(old_token, cart_id=CART, cart_version=1)
    rotated.verify(new_token, cart_id=CART, cart_version=1)
    retired = signer(clock, {"k2": K2}, active="k2")
    with pytest.raises(TokenError) as err:
        retired.verify(old_token, cart_id=CART, cart_version=1)
    assert err.value.reason == "unknown_key"


def test_configuration_errors() -> None:
    with pytest.raises(ValueError, match="shorter"):
        ConfirmationSigner({"k1": b"short"}, "k1", 300)
    with pytest.raises(ValueError, match="active"):
        ConfirmationSigner({"k1": K1}, "k2", 300)
    with pytest.raises(ValueError, match="key id"):
        ConfirmationSigner({"k.1": K1}, "k.1", 300)


def test_parse_keys() -> None:
    assert parse_keys("k1:" + "a" * 32 + ", k2:" + "b" * 32) == {"k1": K1, "k2": K2}
    for bad in ("k1", "k1:", ":secret"):
        with pytest.raises(ValueError, match="kid:secret"):
            parse_keys(bad)
    with pytest.raises(ValueError, match="duplicate"):
        parse_keys("k1:a,k1:b")
