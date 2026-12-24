"""Output schemas of the MCP tools: the shapes core's API returns, as published to hosts.

They mirror core's response models field for field (a test checks them against
core's OpenAPI), so a host sees exactly what core computed. Money is integer
paise everywhere (I2); nothing here computes or rounds it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Paise = int


class Option(BaseModel):
    id: str
    slug: str
    name_en: str
    name_hi: str
    price_delta_paise: Paise
    is_default: bool


class OptionGroup(BaseModel):
    id: str
    key: str = Field(description="e.g. size, spice, addons")
    name_en: str
    name_hi: str
    min_select: int
    max_select: int
    options: list[Option]


class MenuItem(BaseModel):
    """One dish as the menu lists it."""

    id: str
    slug: str
    category_id: str
    name_en: str
    name_hi: str
    aliases: list[str]
    description: str
    price_paise: Paise = Field(description="Base price before options, in paise")
    is_veg: bool
    is_jain: bool
    spice_level: int = Field(description="0 (none) to 3 (hot)")
    allergens_listed: list[str] = Field(
        description="Allergens the menu lists for this dish. Not a promise it is free of others."
    )
    available: bool
    option_groups: list[OptionGroup]


class Reason(BaseModel):
    kind: Literal["name", "alias", "tag", "text", "semantic", "filter"]
    matched: str | None
    score: float


class Constraint(BaseModel):
    kind: str
    value: str
    phrase: str = Field(description="The guest's words that set it")


class AppliedFilters(BaseModel):
    veg: bool | None
    jain_only: bool
    max_spice: int | None
    categories: list[str] | None
    exclude_allergens: list[str]
    available_only: bool
    contradictory: bool = Field(description="The constraints exclude every dish")


class SearchHit(BaseModel):
    item_id: str
    slug: str
    name_en: str
    name_hi: str
    category: str
    price_paise: Paise
    is_veg: bool
    is_jain: bool
    spice_level: int
    allergens_listed: list[str]
    available: bool
    score: float
    reasons: list[Reason] = Field(description="Why this dish matched")


class SearchResult(BaseModel):
    mode: Literal["hybrid", "lexical", "vector"]
    filters: AppliedFilters = Field(description="Filters applied: yours plus the guest's words")
    constraints: list[Constraint] = Field(description="Constraints read from the query")
    notices: list[str] = Field(description="Say these to the guest (e.g. the allergen caveat)")
    notes: list[str]
    hits: list[SearchHit]


class Resolution(BaseModel):
    status: Literal["matched", "ambiguous", "no_match"] = Field(
        description="matched: one dish, confidently; ambiguous: ask the guest which "
        "candidate they meant; no_match: candidates are suggestions only"
    )
    mode: Literal["hybrid", "lexical"]
    candidates: list[SearchHit]
    notes: list[str]


class LineOption(BaseModel):
    option_id: str
    group_key: str
    slug: str
    name_en: str
    name_hi: str
    price_delta_paise: Paise


class CartLine(BaseModel):
    id: str = Field(description="line_id for update_cart_line and remove_from_cart")
    item_id: str
    name_en: str
    name_hi: str
    qty: int
    options: list[LineOption]
    unit_price_paise: Paise
    line_total_paise: Paise
    available: bool


class Totals(BaseModel):
    subtotal_paise: Paise
    packaging_paise: Paise
    tax_paise: Paise
    tax_rate_bps: int
    total_paise: Paise


class Cart(BaseModel):
    """A cart priced by the restaurant's engine from current menu data."""

    id: str
    channel: Literal["dine_in", "takeaway"]
    table_number: int | None
    status: str
    version: int = Field(description="Pass as expected_version on the next change")
    note: str | None
    lines: list[CartLine]
    totals: Totals


class Readback(BaseModel):
    """What to read to the guest, and the token that lets this exact cart be ordered."""

    cart: Cart
    text_en: str = Field(description="The read-back in English")
    text_hi: str = Field(description="The read-back in Hindi")
    text_hinglish: str = Field(description="The read-back in Hinglish, in Latin letters")
    confirmation_token: str = Field(
        description="Pass to place_order with cart.version, only after the guest says yes"
    )
    expires_at: datetime


class OrderLine(BaseModel):
    item_id: str
    name_en: str
    name_hi: str
    qty: int
    unit_price_paise: Paise
    options: list[LineOption]
    line_total_paise: Paise


class Order(BaseModel):
    id: str
    cart_id: str
    number: str = Field(description="Say this to the guest")
    status: str
    payment_status: str
    channel: str
    table_number: int | None
    note: str | None
    lines: list[OrderLine]
    totals: Totals
    version: int
    created_at: datetime


class StaffRequest(BaseModel):
    request_id: str
    status: Literal["open"]


class Contact(BaseModel):
    phone_hash: str
    masked_phone: str
    whatsapp_consent: bool
