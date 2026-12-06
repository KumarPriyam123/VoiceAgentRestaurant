"""Order lifecycle: an explicit transition table, plus the order number format."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

TRANSITIONS: Mapping[str, frozenset[str]] = {
    "placed": frozenset({"accepted", "cancelled"}),
    "accepted": frozenset({"preparing", "cancelled"}),
    "preparing": frozenset({"ready"}),
    "ready": frozenset({"completed"}),
    "completed": frozenset(),
    "cancelled": frozenset(),
}


def can_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


def order_number(prefix: str, business_date: date, daily_seq: int) -> str:
    """``CC-261206-007``: prefix, local business date, sequence within that day.

    Short enough to say aloud and read on WhatsApp, unique per restaurant, and
    it tells kitchen staff which day an order belongs to.
    """
    if daily_seq < 1:
        raise ValueError("daily_seq starts at 1")
    return f"{prefix}-{business_date:%y%m%d}-{daily_seq:03d}"
