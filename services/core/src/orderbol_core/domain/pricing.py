"""Cart pricing in integer paise (I2).

Every price comes from menu data passed in by the caller; nothing here accepts
a price from a request. Totals:

    subtotal  = sum(unit price * qty) over lines
    packaging = restaurant fee, takeaway carts with at least one line only
    tax       = round_half_up((subtotal + packaging) * tax_rate_bps / 10000)
    total     = subtotal + packaging + tax
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

BPS_DENOMINATOR = 10_000


@dataclass(frozen=True, slots=True)
class OptionSpec:
    id: UUID
    group_key: str
    slug: str
    name_en: str
    name_hi: str
    price_delta_paise: int
    is_default: bool


@dataclass(frozen=True, slots=True)
class GroupSpec:
    id: UUID
    key: str
    name_en: str
    name_hi: str
    min_select: int
    max_select: int
    options: tuple[OptionSpec, ...]


@dataclass(frozen=True, slots=True)
class ItemSpec:
    id: UUID
    slug: str
    name_en: str
    name_hi: str
    price_paise: int
    available: bool
    groups: tuple[GroupSpec, ...] = ()


class OptionError(ValueError):
    """The chosen options do not fit the item's option groups."""

    def __init__(self, message: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.details = details


def resolve_options(item: ItemSpec, chosen: Iterable[UUID]) -> tuple[OptionSpec, ...]:
    """Validate a choice of options and fill in group defaults.

    Returns the options in menu order (group order, then option order), so two
    equivalent choices always produce the same tuple.
    """
    chosen_list = list(chosen)
    chosen_set = set(chosen_list)
    if len(chosen_set) != len(chosen_list):
        raise OptionError("an option was chosen twice", {"item_id": str(item.id)})
    known = {o.id for g in item.groups for o in g.options}
    unknown = chosen_set - known
    if unknown:
        raise OptionError(
            "unknown option for this item",
            {"item_id": str(item.id), "unknown_option_ids": sorted(str(u) for u in unknown)},
        )
    resolved: list[OptionSpec] = []
    missing: list[str] = []
    too_many: list[str] = []
    for group in item.groups:
        picked = [o for o in group.options if o.id in chosen_set]
        if not picked:
            picked = [o for o in group.options if o.is_default]
        if len(picked) < group.min_select:
            missing.append(group.key)
        if len(picked) > group.max_select:
            too_many.append(group.key)
        resolved.extend(picked)
    if missing or too_many:
        details: dict[str, Any] = {"item_id": str(item.id)}
        if missing:
            details["missing_groups"] = [
                {
                    "key": g.key,
                    "name_en": g.name_en,
                    "name_hi": g.name_hi,
                    "choices": [o.slug for o in g.options],
                }
                for g in item.groups
                if g.key in missing
            ]
        if too_many:
            details["too_many_in_groups"] = too_many
        raise OptionError("options do not satisfy the item's choices", details)
    return tuple(resolved)


def unit_price(item: ItemSpec, options: Sequence[OptionSpec]) -> int:
    price = item.price_paise + sum(o.price_delta_paise for o in options)
    if price < 0:
        raise ValueError(f"menu data gives {item.slug} a negative price")
    return price


@dataclass(frozen=True, slots=True)
class PricedLine:
    line_id: UUID
    item: ItemSpec
    qty: int
    options: tuple[OptionSpec, ...]
    unit_price_paise: int

    @property
    def line_total_paise(self) -> int:
        return self.unit_price_paise * self.qty


def price_line(line_id: UUID, item: ItemSpec, qty: int, option_ids: Iterable[UUID]) -> PricedLine:
    options = resolve_options(item, option_ids)
    return PricedLine(line_id, item, qty, options, unit_price(item, options))


@dataclass(frozen=True, slots=True)
class Totals:
    subtotal_paise: int
    packaging_paise: int
    tax_paise: int
    total_paise: int
    tax_rate_bps: int


def tax_on(amount_paise: int, rate_bps: int) -> int:
    """Tax in paise, rounded half up, using integer arithmetic only."""
    if amount_paise < 0 or not 0 <= rate_bps <= BPS_DENOMINATOR:
        raise ValueError("amount must be >= 0 and rate within 0..10000 bps")
    return (amount_paise * rate_bps + BPS_DENOMINATOR // 2) // BPS_DENOMINATOR


def compute_totals(
    line_totals_paise: Sequence[int],
    *,
    channel: str,
    tax_rate_bps: int,
    packaging_fee_paise: int,
) -> Totals:
    subtotal = sum(line_totals_paise)
    packaging = packaging_fee_paise if channel == "takeaway" and line_totals_paise else 0
    tax = tax_on(subtotal + packaging, tax_rate_bps)
    return Totals(
        subtotal_paise=subtotal,
        packaging_paise=packaging,
        tax_paise=tax,
        total_paise=subtotal + packaging + tax,
        tax_rate_bps=tax_rate_bps,
    )
