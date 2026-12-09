"""Menu reads, item specs for pricing, and availability (staff only)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Row, func, select, update
from sqlalchemy.sql import literal
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.domain.pricing import GroupSpec, ItemSpec, OptionSpec
from orderbol_core.errors import NotFoundError
from orderbol_core.schema import (
    item_options,
    menu_categories,
    menu_items,
    option_groups,
    restaurants,
)
from orderbol_core.store.outbox import emit


@dataclass(frozen=True, slots=True)
class Restaurant:
    id: UUID
    slug: str
    name: str
    timezone: str
    order_prefix: str
    tax_rate_bps: int
    packaging_fee_paise: int


@dataclass(frozen=True, slots=True)
class MenuItem:
    spec: ItemSpec
    category_id: UUID
    aliases: tuple[str, ...]
    description: str
    is_veg: bool
    is_jain: bool
    spice_level: int
    allergens_listed: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MenuCategory:
    id: UUID
    slug: str
    name_en: str
    name_hi: str
    items: tuple[MenuItem, ...]


async def get_restaurant(
    conn: AsyncConnection, *, slug: str | None = None, id: UUID | None = None
) -> Restaurant:
    query = select(restaurants)
    query = query.where(restaurants.c.slug == slug) if slug else query.where(restaurants.c.id == id)
    row = (await conn.execute(query)).first()
    if row is None:
        raise NotFoundError("RESTAURANT_NOT_FOUND", "restaurant is not seeded", {"slug": slug})
    return Restaurant(
        id=row.id,
        slug=row.slug,
        name=row.name,
        timezone=row.timezone,
        order_prefix=row.order_prefix,
        tax_rate_bps=row.tax_rate_bps,
        packaging_fee_paise=row.packaging_fee_paise,
    )


async def _groups_for(
    conn: AsyncConnection, item_ids: list[UUID] | None, restaurant_id: UUID
) -> dict[UUID, tuple[GroupSpec, ...]]:
    gq = (
        select(option_groups)
        .join(menu_items, menu_items.c.id == option_groups.c.item_id)
        .where(menu_items.c.restaurant_id == restaurant_id)
        .order_by(option_groups.c.item_id, option_groups.c.sort_order)
    )
    oq = (
        select(item_options, option_groups.c.key.label("group_key"))
        .join(option_groups, option_groups.c.id == item_options.c.group_id)
        .join(menu_items, menu_items.c.id == item_options.c.item_id)
        .where(menu_items.c.restaurant_id == restaurant_id)
        .order_by(item_options.c.group_id, item_options.c.sort_order)
    )
    if item_ids is not None:
        gq = gq.where(option_groups.c.item_id.in_(item_ids))
        oq = oq.where(item_options.c.item_id.in_(item_ids))
    options: dict[UUID, list[OptionSpec]] = defaultdict(list)
    for o in await conn.execute(oq):
        options[o.group_id].append(
            OptionSpec(
                id=o.id,
                group_key=o.group_key,
                slug=o.slug,
                name_en=o.name_en,
                name_hi=o.name_hi,
                price_delta_paise=o.price_delta_paise,
                is_default=o.is_default,
            )
        )
    groups: dict[UUID, list[GroupSpec]] = defaultdict(list)
    for g in await conn.execute(gq):
        groups[g.item_id].append(
            GroupSpec(
                id=g.id,
                key=g.key,
                name_en=g.name_en,
                name_hi=g.name_hi,
                min_select=g.min_select,
                max_select=g.max_select,
                options=tuple(options[g.id]),
            )
        )
    return {item_id: tuple(gs) for item_id, gs in groups.items()}


def _spec(r: Row[Any], groups: dict[UUID, tuple[GroupSpec, ...]]) -> ItemSpec:
    return ItemSpec(
        id=r.id,
        slug=r.slug,
        name_en=r.name_en,
        name_hi=r.name_hi,
        price_paise=r.price_paise,
        available=r.available,
        groups=groups.get(r.id, ()),
    )


async def load_item_specs(
    conn: AsyncConnection, restaurant_id: UUID, item_ids: Iterable[UUID]
) -> dict[UUID, ItemSpec]:
    ids = list(set(item_ids))
    if not ids:
        return {}
    rows = await conn.execute(
        select(menu_items).where(
            menu_items.c.restaurant_id == restaurant_id, menu_items.c.id.in_(ids)
        )
    )
    groups = await _groups_for(conn, ids, restaurant_id)
    return {row.id: _spec(row, groups) for row in rows}


async def load_menu(conn: AsyncConnection, restaurant_id: UUID) -> tuple[MenuCategory, ...]:
    cats = await conn.execute(
        select(menu_categories)
        .where(menu_categories.c.restaurant_id == restaurant_id)
        .order_by(menu_categories.c.sort_order)
    )
    items = await conn.execute(
        select(menu_items)
        .where(menu_items.c.restaurant_id == restaurant_id)
        .order_by(menu_items.c.sort_order)
    )
    groups = await _groups_for(conn, None, restaurant_id)
    by_category: dict[UUID, list[MenuItem]] = defaultdict(list)
    for row in items:
        by_category[row.category_id].append(_menu_item(row, groups))
    return tuple(
        MenuCategory(
            id=c.id,
            slug=c.slug,
            name_en=c.name_en,
            name_hi=c.name_hi,
            items=tuple(by_category[c.id]),
        )
        for c in cats
    )


def _menu_item(r: Row[Any], groups: dict[UUID, tuple[GroupSpec, ...]]) -> MenuItem:
    return MenuItem(
        spec=_spec(r, groups),
        category_id=r.category_id,
        aliases=tuple(r.aliases),
        description=r.description,
        is_veg=r.is_veg,
        is_jain=r.is_jain,
        spice_level=r.spice_level,
        allergens_listed=tuple(r.allergens_listed),
    )


async def get_menu_item(conn: AsyncConnection, restaurant_id: UUID, item_id: UUID) -> MenuItem:
    row = (
        await conn.execute(
            select(menu_items).where(
                menu_items.c.restaurant_id == restaurant_id, menu_items.c.id == item_id
            )
        )
    ).first()
    if row is None:
        raise NotFoundError("ITEM_NOT_FOUND", "no such menu item", {"item_id": str(item_id)})
    groups = await _groups_for(conn, [item_id], restaurant_id)
    return _menu_item(row, groups)


async def set_availability(
    conn: AsyncConnection, restaurant_id: UUID, item_id: UUID, available: bool
) -> MenuItem:
    changed = await conn.execute(
        update(menu_items)
        .where(
            menu_items.c.restaurant_id == restaurant_id,
            menu_items.c.id == item_id,
            menu_items.c.available.is_distinct_from(available),
        )
        .values(available=available, updated_at=func.now())
        .returning(menu_items.c.slug)
    )
    row = changed.first()
    item = await get_menu_item(conn, restaurant_id, item_id)  # NotFoundError if missing
    if row is not None:
        await emit(
            conn,
            aggregate_type="menu_item",
            aggregate_id=item_id,
            event_type="menu.item_availability_changed",
            payload={"item_id": item_id, "slug": row.slug, "available": available},
        )
    return item


ALTERNATIVES_MAX = 3


async def alternatives(
    conn: AsyncConnection, item_ids: Iterable[UUID], limit: int = ALTERNATIVES_MAX
) -> dict[UUID, list[dict[str, Any]]]:
    """Dishes to offer instead of sold-out ones, per item id.

    Available dishes from the same category, vegetarian when the sold-out dish
    is, closest in price first (then by name, so the order is stable). Only the
    menu's own data decides; nothing here guesses at taste.
    """
    out: dict[UUID, list[dict[str, Any]]] = {}
    for item_id in dict.fromkeys(item_ids):
        src = (
            await conn.execute(select(menu_items).where(menu_items.c.id == item_id))
        ).first()
        if src is None:
            out[item_id] = []
            continue
        query = (
            select(
                menu_items.c.id,
                menu_items.c.name_en,
                menu_items.c.name_hi,
                menu_items.c.price_paise,
                menu_items.c.is_veg,
            )
            .where(
                menu_items.c.restaurant_id == src.restaurant_id,
                menu_items.c.category_id == src.category_id,
                menu_items.c.available.is_(True),
                menu_items.c.id != src.id,
            )
            .order_by(
                func.abs(menu_items.c.price_paise - literal(src.price_paise)),
                menu_items.c.name_en,
            )
            .limit(limit)
        )
        if src.is_veg:
            query = query.where(menu_items.c.is_veg.is_(True))
        rows = await conn.execute(query)
        out[item_id] = [
            {
                "item_id": str(r.id),
                "name_en": r.name_en,
                "name_hi": r.name_hi,
                "price_paise": r.price_paise,
                "is_veg": r.is_veg,
            }
            for r in rows
        ]
    return out
