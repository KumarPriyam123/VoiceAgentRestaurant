"""Pricing: unit cases plus a property test over random carts (I2)."""

import uuid
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from orderbol_core.domain.pricing import (
    GroupSpec,
    ItemSpec,
    OptionError,
    OptionSpec,
    compute_totals,
    price_line,
    resolve_options,
    tax_on,
)


def _option(group: str, slug: str, delta: int = 0, default: bool = False) -> OptionSpec:
    return OptionSpec(uuid.uuid4(), group, slug, slug.title(), "विकल्प", delta, default)


def _item(price: int, *groups: GroupSpec, available: bool = True) -> ItemSpec:
    return ItemSpec(uuid.uuid4(), "dish", "Dish", "डिश", price, available, groups)


HALF = _option("size", "half", -13000)
FULL = _option("size", "full", 0, default=True)
SIZE = GroupSpec(uuid.uuid4(), "size", "Size", "साइज़", 1, 1, (HALF, FULL))
MILD = _option("spice", "mild")
HOT = _option("spice", "hot")
SPICE = GroupSpec(uuid.uuid4(), "spice", "Spice", "तीखापन", 0, 1, (MILD, HOT))
BUTTER = _option("addons", "butter", 2500)
GRAVY = _option("addons", "gravy", 4000)
ADDONS = GroupSpec(uuid.uuid4(), "addons", "Add-ons", "ऐड-ऑन", 0, 2, (BUTTER, GRAVY))
SWEET = _option("taste", "sweet")
SALTED = _option("taste", "salted")
TASTE = GroupSpec(uuid.uuid4(), "taste", "Taste", "स्वाद", 1, 1, (SWEET, SALTED))

CURRY = _item(42000, SIZE, SPICE, ADDONS)
SODA = _item(8000, TASTE)


def test_defaults_fill_unchosen_groups() -> None:
    assert resolve_options(CURRY, []) == (FULL,)


def test_choice_replaces_default_and_keeps_menu_order() -> None:
    chosen = [GRAVY.id, HOT.id, HALF.id, BUTTER.id]
    assert resolve_options(CURRY, chosen) == (HALF, HOT, BUTTER, GRAVY)


def test_unit_price_adds_deltas() -> None:
    line = price_line(uuid.uuid4(), CURRY, 3, [HALF.id, BUTTER.id])
    assert line.unit_price_paise == 42000 - 13000 + 2500
    assert line.line_total_paise == 3 * 31500


def test_required_choice_without_default_is_missing() -> None:
    with pytest.raises(OptionError) as err:
        resolve_options(SODA, [])
    assert err.value.details["missing_groups"][0]["key"] == "taste"
    assert err.value.details["missing_groups"][0]["choices"] == ["sweet", "salted"]


def test_two_choices_in_single_choice_group_rejected() -> None:
    with pytest.raises(OptionError) as err:
        resolve_options(CURRY, [HALF.id, FULL.id])
    assert err.value.details["too_many_in_groups"] == ["size"]


def test_option_of_another_item_rejected() -> None:
    with pytest.raises(OptionError) as err:
        resolve_options(SODA, [HALF.id])
    assert err.value.details["unknown_option_ids"] == [str(HALF.id)]


def test_duplicate_option_rejected() -> None:
    with pytest.raises(OptionError):
        resolve_options(CURRY, [BUTTER.id, BUTTER.id])


@pytest.mark.parametrize(
    ("amount", "bps", "tax"),
    [
        (0, 500, 0),
        (100, 500, 5),
        (10, 500, 1),  # 0.5 paise rounds half up
        (9, 500, 0),  # 0.45 paise rounds down
        (86000, 500, 4300),
        (12345, 1800, 2222),  # 2222.1
        (1, 10000, 1),
    ],
)
def test_tax_rounds_half_up(amount: int, bps: int, tax: int) -> None:
    assert tax_on(amount, bps) == tax


def test_packaging_only_for_takeaway_with_lines() -> None:
    kw = {"tax_rate_bps": 500, "packaging_fee_paise": 2000}
    assert compute_totals([1000], channel="takeaway", **kw).packaging_paise == 2000
    assert compute_totals([1000], channel="dine_in", **kw).packaging_paise == 0
    empty = compute_totals([], channel="takeaway", **kw)
    assert (empty.packaging_paise, empty.total_paise) == (0, 0)


def test_tax_applies_to_subtotal_plus_packaging() -> None:
    totals = compute_totals(
        [40000, 6000], channel="takeaway", tax_rate_bps=500, packaging_fee_paise=2000
    )
    assert totals.subtotal_paise == 46000
    assert totals.tax_paise == 2400  # 5% of 48000
    assert totals.total_paise == 46000 + 2000 + 2400


# ---------- property test (DoD) ----------

money = st.integers(min_value=0, max_value=1_000_000)


@st.composite
def menu_items(draw: st.DrawFn) -> ItemSpec:
    groups = []
    for key in draw(st.lists(st.sampled_from(["size", "spice", "addons"]), unique=True)):
        n = draw(st.integers(1, 4))
        options = tuple(
            _option(
                key, f"{key}{i}", draw(st.integers(0, 50_000)), default=(i == 0 and key == "size")
            )
            for i in range(n)
        )
        min_select = 1 if key == "size" else 0
        groups.append(GroupSpec(uuid.uuid4(), key, key, "समूह", min_select, n, options))
    return _item(draw(money), *groups)


@st.composite
def cart_lines(draw: st.DrawFn) -> list[tuple[ItemSpec, int, list[uuid.UUID]]]:
    lines = []
    for item in draw(st.lists(menu_items(), max_size=25)):
        chosen = []
        for group in item.groups:
            picked = draw(
                st.lists(st.sampled_from(group.options), unique=True, max_size=group.max_select)
            )
            chosen.extend(o.id for o in picked)
        lines.append((item, draw(st.integers(1, 20)), chosen))
    return lines


@settings(max_examples=300, deadline=None)
@given(
    lines=cart_lines(),
    channel=st.sampled_from(["dine_in", "takeaway"]),
    tax_rate_bps=st.integers(0, 10_000),
    packaging=st.integers(0, 10_000),
)
def test_total_is_lines_plus_tax_plus_packaging(
    lines: list[tuple[ItemSpec, int, list[uuid.UUID]]],
    channel: str,
    tax_rate_bps: int,
    packaging: int,
) -> None:
    priced = [price_line(uuid.uuid4(), item, qty, chosen) for item, qty, chosen in lines]
    totals = compute_totals(
        [p.line_total_paise for p in priced],
        channel=channel,
        tax_rate_bps=tax_rate_bps,
        packaging_fee_paise=packaging,
    )
    line_sum = sum(p.unit_price_paise * p.qty for p in priced)
    expected_packaging = packaging if channel == "takeaway" and lines else 0

    for value in (
        totals.subtotal_paise,
        totals.packaging_paise,
        totals.tax_paise,
        totals.total_paise,
        *(p.unit_price_paise for p in priced),
        *(p.line_total_paise for p in priced),
    ):
        assert type(value) is int
        assert value >= 0
    assert totals.subtotal_paise == line_sum
    assert totals.packaging_paise == expected_packaging
    assert totals.total_paise == line_sum + totals.tax_paise + totals.packaging_paise
    # Tax is the exact rational amount rounded half up, to the paisa.
    exact = Fraction((line_sum + expected_packaging) * tax_rate_bps, 10_000)
    assert totals.tax_paise == int(exact + Fraction(1, 2))
    for p, (item, _, _) in zip(priced, lines, strict=True):
        assert p.unit_price_paise == item.price_paise + sum(o.price_delta_paise for o in p.options)
