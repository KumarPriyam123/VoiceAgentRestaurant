"""Seed menu: shape of the YAML, validation of mistakes, idempotent load."""

import copy
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError
from sqlalchemy import func, select, update

from orderbol_core.db import create_engine
from orderbol_core.schema import item_options, menu_items, option_groups
from orderbol_core.seed import (
    DEFAULT_SEED_FILE,
    MenuSeed,
    SeedRows,
    apply_seed,
    build_rows,
    load_menu,
)

DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def raw_menu() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(Path(DEFAULT_SEED_FILE).read_text(encoding="utf-8"))
    return data


def test_menu_shape_matches_the_brief() -> None:
    menu = load_menu()
    assert 60 <= len(menu.items) <= 80
    assert 7 <= len(menu.categories) <= 9
    assert menu.restaurant.name == "Chulha & Co."
    for item in menu.items:
        assert 3 <= len(item.aliases) <= 6, item.slug
        assert DEVANAGARI.search(item.name_hi), item.slug
    assert any(item.jain for item in menu.items)
    assert any(not item.veg for item in menu.items)
    assert any(item.sizes for item in menu.items)
    assert any(item.addons for item in menu.items)
    assert any(item.spice_choice for item in menu.items)


def test_alias_variants_from_the_brief_are_present() -> None:
    aliases = {a for item in load_menu().items for a in item.aliases}
    assert {"paneer makhni", "panir tikka", "dal makhni"} <= aliases


def test_rows_are_deterministic() -> None:
    a, b = build_rows(load_menu()), build_rows(load_menu())
    assert [r["id"] for r in a.items] == [r["id"] for r in b.items]
    assert [r["id"] for r in a.options] == [r["id"] for r in b.options]


def test_sizes_become_deltas_from_the_default() -> None:
    rows = build_rows(load_menu())
    item = next(r for r in rows.items if r["slug"] == "butter-chicken")
    assert item["price_paise"] == 42000  # full
    sizes = {o["slug"]: o for o in rows.options if o["item_id"] == item["id"]}
    assert sizes["half"]["price_delta_paise"] == 26000 - 42000
    assert sizes["full"]["is_default"] is True


def _item(data: dict[str, Any], slug: str) -> dict[str, Any]:
    return next(i for c in data["categories"] for i in c["items"] if i["slug"] == slug)


MISTAKES = {
    "jain but not veg": lambda d: _item(d, "chicken-tikka").update(jain=True),
    "unknown addon": lambda d: _item(d, "butter-chicken")["addons"].append("gold_leaf"),
    "unknown allergen": lambda d: _item(d, "kheer")["allergens"].append("milk"),
    "latin Hindi name": lambda d: _item(d, "kheer").update(name_hi="Kheer"),
    "price and sizes": lambda d: _item(d, "butter-chicken").update(price_paise=100),
    "too few aliases": lambda d: _item(d, "kheer").update(aliases=["khir"]),
    "alias shared by two items": lambda d: _item(d, "kheer")["aliases"].append("phirnee"),
    "upper-case alias": lambda d: _item(d, "kheer")["aliases"].append("Kheer Rice"),
    "duplicate slug": lambda d: d["categories"][0]["items"].append(
        copy.deepcopy(_item(d, "kheer"))
    ),
    "negative price": lambda d: _item(d, "kheer").update(price_paise=-1),
    "string price": lambda d: _item(d, "kheer").update(price_paise="110"),
    "unknown field": lambda d: _item(d, "kheer").update(price=110),
}


@pytest.mark.parametrize("mistake", MISTAKES)
def test_seed_mistakes_are_rejected(mistake: str) -> None:
    data = raw_menu()
    MISTAKES[mistake](data)
    with pytest.raises(ValidationError):
        MenuSeed.model_validate(data)


async def _counts(dsn: str) -> tuple[int, int, int]:
    engine = create_engine(dsn)
    try:
        async with engine.connect() as conn:
            result = []
            for table in (menu_items, option_groups, item_options):
                count = await conn.execute(select(func.count()).select_from(table))
                result.append(count.scalar_one())
            return result[0], result[1], result[2]
    finally:
        await engine.dispose()


async def test_seed_is_idempotent_and_keeps_staff_availability(
    db: str, seed_rows: SeedRows
) -> None:
    before = await _counts(db)
    assert before == (len(seed_rows.items), len(seed_rows.groups), len(seed_rows.options))
    engine = create_engine(db)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(menu_items).where(menu_items.c.slug == "kheer").values(available=False)
            )
            summary = await apply_seed(conn, seed_rows)
            available = await conn.execute(
                select(menu_items.c.available).where(menu_items.c.slug == "kheer")
            )
            assert available.scalar_one() is False
        assert summary.items == len(seed_rows.items)
        assert summary.retired_items == 0
    finally:
        await engine.dispose()
    assert await _counts(db) == before
