"""Menu seed: validate the reviewable YAML menu and upsert it idempotently.

Usage: ``python -m orderbol_core.seed [--file PATH] [--dsn DSN]`` (DSN defaults to
``DATABASE_URL``).

IDs are uuid5 values of stable slugs, so running the seed again updates rows in
place and never duplicates them. A re-seed never resets availability, which
staff control at runtime. Items that disappear from the YAML are marked
unavailable instead of deleted, because past orders still reference them.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import Table, delete, func, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core import schema as s
from orderbol_core.db import create_engine
from orderbol_core.store.search import refresh_search_index

SEED_NAMESPACE = uuid.UUID("0b6c1f4e-63a5-4f8e-9d0a-5c2f7e3b8a41")
DEFAULT_SEED_FILE = Path(__file__).resolve().parents[2] / "seed" / "chulha.yaml"

# Allergen words the menu may list. Anything else is a typo in the seed.
ALLERGENS = frozenset(
    {"dairy", "gluten", "nuts", "peanuts", "soy", "egg", "fish", "shellfish", "sesame", "mustard"}
)
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")

# Labels for the option groups the loader builds from the item shorthand.
SIZE_GROUP = ("size", "Size", "साइज़")
SPICE_GROUP = ("spice", "Spice level", "तीखापन")
ADDON_GROUP = ("addons", "Add-ons", "ऐड-ऑन")

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=60)]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=40)]
Label = Annotated[str, StringConstraints(min_length=1, max_length=80)]
Paise = Annotated[int, Field(ge=0, le=10_000_000)]


def seed_id(*parts: str) -> uuid.UUID:
    """Deterministic id for a seeded row, from its path of slugs."""
    return uuid.uuid5(SEED_NAMESPACE, "/".join(parts))


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Names(_Model):
    name_en: Label
    name_hi: Label

    @field_validator("name_hi")
    @classmethod
    def _devanagari(cls, value: str) -> str:
        if not _DEVANAGARI.search(value):
            raise ValueError("name_hi must be written in Devanagari")
        return value


class AddonSeed(Names):
    price_delta_paise: Paise


class ChoiceSeed(Names):
    """A required single choice with no default (the guest must pick one)."""

    key: Key
    options: dict[Key, Names] = Field(min_length=2)


class RestaurantSeed(_Model):
    slug: Slug
    name: Label
    timezone: Label
    order_prefix: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2,4}$")]
    tax_rate_bps: Annotated[int, Field(ge=0, le=10_000)]
    packaging_fee_paise: Paise
    tables: Annotated[int, Field(ge=1, le=200)]


class ItemSeed(Names):
    slug: Slug
    aliases: list[Label] = Field(min_length=3, max_length=6)
    description: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    price_paise: Paise | None = None
    sizes: dict[Key, Annotated[int, Field(gt=0, le=10_000_000)]] | None = None
    default_size: Key | None = None
    veg: bool
    jain: bool = False
    spice: Annotated[int, Field(ge=0, le=3)]
    allergens: list[str]
    spice_choice: bool = False
    addons: list[Key] = Field(default_factory=list)
    choices: ChoiceSeed | None = None

    @model_validator(mode="after")
    def _consistent(self) -> ItemSeed:
        if (self.price_paise is None) == (self.sizes is None):
            raise ValueError(f"{self.slug}: give exactly one of price_paise or sizes")
        if self.sizes is not None:
            if len(self.sizes) < 2:
                raise ValueError(f"{self.slug}: sizes needs at least two entries")
            if self.default_size not in self.sizes:
                raise ValueError(f"{self.slug}: default_size must be one of the sizes")
        elif self.default_size is not None:
            raise ValueError(f"{self.slug}: default_size without sizes")
        if self.jain and not self.veg:
            raise ValueError(f"{self.slug}: a Jain item must be veg")
        unknown = set(self.allergens) - ALLERGENS
        if unknown:
            raise ValueError(f"{self.slug}: unknown allergens {sorted(unknown)}")
        if len(set(self.allergens)) != len(self.allergens):
            raise ValueError(f"{self.slug}: duplicate allergens")
        if len(set(self.addons)) != len(self.addons):
            raise ValueError(f"{self.slug}: duplicate addons")
        for alias in self.aliases:
            if alias != alias.strip().lower():
                raise ValueError(f"{self.slug}: alias {alias!r} must be trimmed lower case")
        if len(set(self.aliases)) != len(self.aliases):
            raise ValueError(f"{self.slug}: duplicate aliases")
        if self.name_en.lower() in self.aliases:
            raise ValueError(f"{self.slug}: an alias repeats the English name")
        return self

    @property
    def base_price_paise(self) -> int:
        if self.sizes is not None and self.default_size is not None:
            return self.sizes[self.default_size]
        assert self.price_paise is not None  # guaranteed by _consistent
        return self.price_paise


class CategorySeed(Names):
    slug: Slug
    # Words guests use for the whole category ("starter", "meetha"); menu search tags.
    tags: list[Label] = Field(default_factory=list, max_length=12)
    items: list[ItemSeed] = Field(min_length=1)

    @model_validator(mode="after")
    def _tags(self) -> CategorySeed:
        for tag in self.tags:
            if tag != tag.strip().lower():
                raise ValueError(f"{self.slug}: tag {tag!r} must be trimmed lower case")
        if len(set(self.tags)) != len(self.tags):
            raise ValueError(f"{self.slug}: duplicate tags")
        return self


class MenuSeed(_Model):
    restaurant: RestaurantSeed
    sizes: dict[Key, Names]
    spice_levels: dict[Key, Names] = Field(min_length=2)
    addons: dict[Key, AddonSeed]
    categories: list[CategorySeed] = Field(min_length=1)

    @model_validator(mode="after")
    def _references(self) -> MenuSeed:
        category_slugs = [c.slug for c in self.categories]
        if len(set(category_slugs)) != len(category_slugs):
            raise ValueError("duplicate category slugs")
        seen_slugs: set[str] = set()
        # Every spoken form (name or alias) must point at one item only, or the
        # menu search in a later phase could not tell two dishes apart.
        spoken: dict[str, str] = {}
        for item in self.items:
            if item.slug in seen_slugs:
                raise ValueError(f"duplicate item slug {item.slug}")
            seen_slugs.add(item.slug)
            for size in item.sizes or {}:
                if size not in self.sizes:
                    raise ValueError(f"{item.slug}: unknown size {size!r}")
            for addon in item.addons:
                if addon not in self.addons:
                    raise ValueError(f"{item.slug}: unknown addon {addon!r}")
            for form in (item.name_en.lower(), *item.aliases):
                owner = spoken.setdefault(form, item.slug)
                if owner != item.slug:
                    raise ValueError(f"{form!r} is used by both {owner} and {item.slug}")
        return self

    @property
    def items(self) -> list[ItemSeed]:
        return [item for category in self.categories for item in category.items]


def load_menu(path: Path = DEFAULT_SEED_FILE) -> MenuSeed:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return MenuSeed.model_validate(raw)


@dataclass
class SeedRows:
    """Plain rows ready for insert, derived from a validated menu."""

    restaurant: dict[str, Any]
    tables: list[dict[str, Any]] = field(default_factory=list)
    categories: list[dict[str, Any]] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    groups: list[dict[str, Any]] = field(default_factory=list)
    options: list[dict[str, Any]] = field(default_factory=list)


def build_rows(menu: MenuSeed) -> SeedRows:
    r = menu.restaurant
    rid = seed_id("restaurant", r.slug)
    rows = SeedRows(
        restaurant={
            "id": rid,
            "slug": r.slug,
            "name": r.name,
            "timezone": r.timezone,
            "order_prefix": r.order_prefix,
            "tax_rate_bps": r.tax_rate_bps,
            "packaging_fee_paise": r.packaging_fee_paise,
        }
    )
    for number in range(1, r.tables + 1):
        rows.tables.append(
            {
                "id": seed_id(r.slug, "table", str(number)),
                "restaurant_id": rid,
                "number": number,
                "label": f"Table {number}",
            }
        )
    item_order = 0
    for cat_order, category in enumerate(menu.categories):
        cat_id = seed_id(r.slug, "category", category.slug)
        rows.categories.append(
            {
                "id": cat_id,
                "restaurant_id": rid,
                "slug": category.slug,
                "name_en": category.name_en,
                "name_hi": category.name_hi,
                "sort_order": cat_order,
                "tags": list(category.tags),
            }
        )
        for item in category.items:
            item_id = seed_id(r.slug, "item", item.slug)
            rows.items.append(
                {
                    "id": item_id,
                    "restaurant_id": rid,
                    "category_id": cat_id,
                    "slug": item.slug,
                    "name_en": item.name_en,
                    "name_hi": item.name_hi,
                    "aliases": list(item.aliases),
                    "description": item.description,
                    "price_paise": item.base_price_paise,
                    "is_veg": item.veg,
                    "is_jain": item.jain,
                    "spice_level": item.spice,
                    "allergens_listed": list(item.allergens),
                    "sort_order": item_order,
                }
            )
            item_order += 1
            _build_groups(rows, menu, r.slug, item_id, item)
    return rows


def _build_groups(
    rows: SeedRows, menu: MenuSeed, rslug: str, item_id: uuid.UUID, item: ItemSeed
) -> None:
    order = 0

    def group(key: str, name_en: str, name_hi: str, min_select: int, max_select: int) -> uuid.UUID:
        nonlocal order
        gid = seed_id(rslug, "item", item.slug, "group", key)
        rows.groups.append(
            {
                "id": gid,
                "item_id": item_id,
                "key": key,
                "name_en": name_en,
                "name_hi": name_hi,
                "min_select": min_select,
                "max_select": max_select,
                "sort_order": order,
            }
        )
        order += 1
        return gid

    def option(
        gid: uuid.UUID, key: str, slug: str, names: Names, delta: int, default: bool, pos: int
    ) -> None:
        rows.options.append(
            {
                "id": seed_id(rslug, "item", item.slug, "group", key, "option", slug),
                "group_id": gid,
                "item_id": item_id,
                "slug": slug,
                "name_en": names.name_en,
                "name_hi": names.name_hi,
                "price_delta_paise": delta,
                "is_default": default,
                "sort_order": pos,
            }
        )

    if item.sizes is not None:
        key, en, hi = SIZE_GROUP
        gid = group(key, en, hi, 1, 1)
        base = item.base_price_paise
        for pos, (size, price) in enumerate(item.sizes.items()):
            default = size == item.default_size
            option(gid, key, size, menu.sizes[size], price - base, default, pos)
    if item.choices is not None:
        c = item.choices
        gid = group(c.key, c.name_en, c.name_hi, 1, 1)
        for pos, (slug, names) in enumerate(c.options.items()):
            option(gid, c.key, slug, names, 0, False, pos)
    if item.spice_choice:
        key, en, hi = SPICE_GROUP
        gid = group(key, en, hi, 0, 1)
        for pos, (slug, names) in enumerate(menu.spice_levels.items()):
            option(gid, key, slug, names, 0, False, pos)
    if item.addons:
        key, en, hi = ADDON_GROUP
        gid = group(key, en, hi, 0, len(item.addons))
        for pos, slug in enumerate(item.addons):
            addon = menu.addons[slug]
            option(gid, key, slug, addon, addon.price_delta_paise, False, pos)


@dataclass(frozen=True)
class SeedSummary:
    restaurant_id: uuid.UUID
    tables: int
    categories: int
    items: int
    option_groups: int
    options: int
    retired_items: int


async def _upsert(
    conn: AsyncConnection, table: Table, rows: Sequence[dict[str, Any]], keep: Sequence[str] = ()
) -> None:
    if not rows:
        return
    stmt = insert(table).values(list(rows))
    changes: dict[str, Any] = {
        name: stmt.excluded[name] for name in rows[0] if name != "id" and name not in keep
    }
    if "updated_at" in table.c:
        changes["updated_at"] = func.now()
    await conn.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=changes))


async def apply_seed(conn: AsyncConnection, rows: SeedRows) -> SeedSummary:
    """Upsert the seed inside the caller's transaction."""
    tz = rows.restaurant["timezone"]
    known = await conn.execute(text("SELECT 1 FROM pg_timezone_names WHERE name = :tz"), {"tz": tz})
    if known.first() is None:
        raise ValueError(f"unknown time zone {tz!r}")

    rid = rows.restaurant["id"]
    item_ids = [row["id"] for row in rows.items]
    await _upsert(conn, s.restaurants, [rows.restaurant])
    await _upsert(conn, s.tables, rows.tables)
    await _upsert(conn, s.menu_categories, rows.categories)
    # Availability belongs to staff at runtime; a re-seed must not undo it.
    await _upsert(conn, s.menu_items, rows.items, keep=("available",))

    # Options and groups of seeded items that the YAML no longer declares.
    await conn.execute(
        delete(s.item_options).where(
            s.item_options.c.item_id.in_(item_ids),
            s.item_options.c.id.not_in([row["id"] for row in rows.options]),
        )
    )
    await conn.execute(
        delete(s.option_groups).where(
            s.option_groups.c.item_id.in_(item_ids),
            s.option_groups.c.id.not_in([row["id"] for row in rows.groups]),
        )
    )
    await _upsert(conn, s.option_groups, rows.groups)
    await _upsert(conn, s.item_options, rows.options)

    retired = await conn.execute(
        update(s.menu_items)
        .where(
            s.menu_items.c.restaurant_id == rid,
            s.menu_items.c.id.not_in(item_ids),
            s.menu_items.c.available.is_(True),
        )
        .values(available=False, updated_at=func.now())
        .returning(s.menu_items.c.id)
    )
    # Search terms and full-text words follow the menu text (embeddings are
    # refreshed separately, because they need the model: see search.refresh).
    await refresh_search_index(conn, rid)
    return SeedSummary(
        restaurant_id=rid,
        tables=len(rows.tables),
        categories=len(rows.categories),
        items=len(rows.items),
        option_groups=len(rows.groups),
        options=len(rows.options),
        retired_items=len(retired.all()),
    )


async def seed_database(dsn: str, path: Path = DEFAULT_SEED_FILE) -> SeedSummary:
    rows = build_rows(load_menu(path))
    engine = create_engine(dsn)
    try:
        async with engine.begin() as conn:
            return await apply_seed(conn, rows)
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load the menu seed into core's database.")
    parser.add_argument("--file", type=Path, default=DEFAULT_SEED_FILE)
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL"))
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("set DATABASE_URL or pass --dsn")
    summary = asyncio.run(seed_database(args.dsn, args.file))
    sys.stdout.write(
        f"seeded {summary.items} items in {summary.categories} categories, "
        f"{summary.option_groups} option groups, {summary.options} options, "
        f"{summary.tables} tables; retired {summary.retired_items}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
