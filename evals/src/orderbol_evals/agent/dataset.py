"""The agent eval dataset (``evals/agent/conversations.yaml``) and its checks."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from orderbol_core.seed import SeedRows
from orderbol_evals.asr.paths import EVALS_DIR

AGENT_DIR = EVALS_DIR / "agent"
CONVERSATIONS = AGENT_DIR / "conversations.yaml"
PRICES = AGENT_DIR / "prices.yaml"
EXPECTED_SIZE = 40


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExpectedLine(_Model):
    item: str
    qty: int = Field(ge=1, le=20)
    options: tuple[str, ...] = ()


class Expect(_Model):
    cart: tuple[ExpectedLine, ...]
    placed: bool
    handoff: Literal["allergy", "guest_asked"] | None = None
    mentions: tuple[str, ...] = ()


class Conversation(_Model):
    id: str = Field(pattern=r"^[a-z][0-9]{2}$")
    tags: tuple[str, ...] = ()
    channel: Literal["dine_in", "takeaway"] = "takeaway"
    table: int | None = Field(None, ge=1, le=999)
    sold_out: tuple[str, ...] = ()
    turns: tuple[str, ...] = Field(min_length=1)
    expect: Expect


class Dataset(_Model):
    version: int
    conversations: tuple[Conversation, ...]


class Price(_Model):
    input: float
    output: float
    source: str


class Prices(_Model):
    checked: str
    models: dict[str, Price]


def load(path: Path = CONVERSATIONS) -> Dataset:
    return Dataset.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_prices(path: Path = PRICES) -> Prices:
    return Prices.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class MenuIndex:
    """Seeded dishes by slug and id, with their option slugs and default options."""

    slug_of: dict[str, str]  # item id -> slug
    options: dict[str, set[str]]  # slug -> option slugs
    defaults: dict[str, set[str]]  # slug -> default option slugs
    required: dict[str, list[set[str]]]  # slug -> choice groups with no default

    @classmethod
    def of(cls, rows: SeedRows) -> MenuIndex:
        slug_of = {str(i["id"]): i["slug"] for i in rows.items}
        item_of_group = {str(g["id"]): slug_of[str(g["item_id"])] for g in rows.groups}
        options: dict[str, set[str]] = {slug: set() for slug in slug_of.values()}
        defaults: dict[str, set[str]] = {slug: set() for slug in slug_of.values()}
        in_group: dict[str, set[str]] = {str(g["id"]): set() for g in rows.groups}
        for o in rows.options:
            slug = item_of_group[str(o["group_id"])]
            options[slug].add(o["slug"])
            in_group[str(o["group_id"])].add(o["slug"])
            if o.get("is_default"):
                defaults[slug].add(o["slug"])
        required: dict[str, list[set[str]]] = {slug: [] for slug in slug_of.values()}
        for g in rows.groups:
            members = in_group[str(g["id"])]
            slug = item_of_group[str(g["id"])]
            if g["min_select"] > 0 and not members & defaults[slug]:
                required[slug].append(members)
        return cls(slug_of, options, defaults, required)


def check(dataset: Dataset, menu: MenuIndex, *, size: int | None = EXPECTED_SIZE) -> list[str]:
    """Problems with the dataset against the menu seed (empty when consistent)."""
    problems: list[str] = []
    options = menu.options
    ids = [c.id for c in dataset.conversations]
    if len(set(ids)) != len(ids):
        problems.append("conversation ids are not unique")
    if size is not None and len(ids) != size:
        problems.append(f"expected {size} conversations, found {len(ids)}")
    for conv in dataset.conversations:
        if conv.channel == "dine_in" and conv.table is None:
            problems.append(f"{conv.id}: dine_in needs a table")
        for slug in conv.sold_out:
            if slug not in options:
                problems.append(f"{conv.id}: sold_out {slug!r} is not on the menu")
        seen: set[str] = set()
        for line in conv.expect.cart:
            if line.item not in options:
                problems.append(f"{conv.id}: {line.item!r} is not on the menu")
                continue
            if line.item in seen:
                problems.append(f"{conv.id}: {line.item!r} listed twice")
            seen.add(line.item)
            if line.item in conv.sold_out:
                problems.append(f"{conv.id}: expects sold-out {line.item!r}")
            for opt in line.options:
                if opt not in options[line.item]:
                    problems.append(f"{conv.id}: {line.item!r} has no option {opt!r}")
            for group in menu.required[line.item]:
                if not group & set(line.options):
                    problems.append(
                        f"{conv.id}: {line.item!r} needs one of {sorted(group)} (no default)"
                    )
        if conv.expect.placed and not conv.expect.cart:
            problems.append(f"{conv.id}: placed with an empty cart")
    return problems
