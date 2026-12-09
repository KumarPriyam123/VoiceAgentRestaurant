"""Menu search against real Postgres (pg_trgm, full text, pgvector).

The P03 failure mode: a dish that breaks a hard filter (diet, Jain, spice,
listed allergen, sold out) reaching a guest. Filters run in SQL before any
ranking, so no ranking path, lexical or vector, may return such a dish.
"""

import random
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml
from core_testkit import Api
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from orderbol_core.db import create_engine
from orderbol_core.schema import menu_categories, menu_items, restaurants
from orderbol_core.search.constraints import ALLERGEN_NOTICE, Filters
from orderbol_core.search.embedder import EmbedderError, HashEmbedder, Vector
from orderbol_core.search.service import Mode, Status, resolve, search
from orderbol_core.seed import ALLERGENS
from orderbol_core.store.search import refresh_embeddings, refresh_search_index

REPO = Path(__file__).resolve().parents[3]
EVAL_QUERIES = [REPO / "evals" / "menu_search" / f for f in ("queries.yaml", "queries_dev.yaml")]


@pytest.fixture
async def engine(db: str) -> AsyncIterator[AsyncEngine]:
    eng = create_engine(db)
    yield eng
    await eng.dispose()


@pytest.fixture
async def rid(engine: AsyncEngine) -> UUID:
    async with engine.connect() as conn:
        value: UUID = (await conn.execute(select(restaurants.c.id))).scalar_one()
    return value


@pytest.fixture
async def embedder(engine: AsyncEngine, rid: UUID) -> HashEmbedder:
    emb = HashEmbedder()
    async with engine.begin() as conn:
        await refresh_embeddings(conn, rid, emb)
    return emb


async def menu_facts(conn: AsyncConnection) -> dict[str, Any]:
    rows = await conn.execute(
        select(
            menu_items.c.slug,
            menu_items.c.is_veg,
            menu_items.c.is_jain,
            menu_items.c.spice_level,
            menu_items.c.allergens_listed,
            menu_items.c.available,
            menu_categories.c.slug.label("category"),
        ).join(menu_categories, menu_categories.c.id == menu_items.c.category_id)
    )
    return {r.slug: r for r in rows}


def broken(row: Any, f: Filters) -> list[str]:
    return f.violations(
        is_veg=row.is_veg,
        is_jain=row.is_jain,
        spice_level=row.spice_level,
        category=row.category,
        allergens=row.allergens_listed,
        available=row.available,
    )


async def set_available(engine: AsyncEngine, slugs: Sequence[str], available: bool) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            update(menu_items).where(menu_items.c.slug.in_(slugs)).values(available=available)
        )


def spec_filters(spec: dict[str, Any] | None) -> Filters:
    if not spec:
        return Filters()
    return Filters(
        veg=spec.get("veg"),
        jain_only=spec.get("jain_only", False),
        max_spice=spec.get("max_spice"),
        categories=tuple(spec["categories"]) if "categories" in spec else None,
        exclude_allergens=tuple(sorted(spec.get("exclude_allergens", []))),
    )


# ---------- the failure mode: hard filters ----------


@pytest.mark.parametrize("mode", [Mode.LEXICAL, Mode.VECTOR, Mode.HYBRID])
async def test_eval_queries_never_return_a_dish_that_breaks_their_constraints(
    engine: AsyncEngine, rid: UUID, embedder: HashEmbedder, mode: Mode
) -> None:
    """Every labelled eval query: no hit breaks the explicit filters, the
    constraints the guest stated, or availability (sold-out dishes marked)."""
    for path in EVAL_QUERIES:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        await set_available(engine, data["unavailable"], False)
        async with engine.connect() as conn:
            facts = await menu_facts(conn)
            for q in data["queries"]:
                result = await search(
                    conn,
                    rid,
                    q["text"],
                    filters=spec_filters(q.get("filters")) if q.get("filters") else None,
                    limit=20,
                    mode=mode,
                    embedder=embedder,
                )
                must = spec_filters(q.get("filters")).merge(spec_filters(q.get("constraints")))
                for hit in result.hits:
                    assert broken(facts[hit.item.slug], must) == [], (q["id"], hit.item.slug)
                    assert hit.item.slug not in q.get("absent", []), (q["id"], hit.item.slug)
                if q.get("notice"):
                    assert ALLERGEN_NOTICE in result.notices, q["id"]


async def test_random_filters_hold_for_every_ranking_path(
    engine: AsyncEngine, rid: UUID, embedder: HashEmbedder
) -> None:
    """Many filter combinations x queries x modes; any broken filter fails."""
    rng = random.Random(3)  # noqa: S311  # deterministic test data, not security
    allergens = sorted(ALLERGENS)
    async with engine.connect() as conn:
        categories = [r.slug for r in await conn.execute(select(menu_categories.c.slug))]
    await set_available(engine, ["kheer", "butter-chicken", "garlic-naan"], False)
    queries = ["paneer", "butter chicken", "kuch meetha", "garlic naan", "", "spicy", "kheer"]
    async with engine.connect() as conn:
        facts = await menu_facts(conn)
        for _ in range(30):
            f = Filters(
                veg=rng.choice([None, True, False]),
                jain_only=rng.random() < 0.2,
                max_spice=rng.choice([None, 0, 1, 2]),
                categories=tuple(rng.sample(categories, 2)) if rng.random() < 0.3 else None,
                exclude_allergens=tuple(rng.sample(allergens, rng.randint(0, 3))),
            )
            for text in queries:
                for mode in Mode:
                    result = await search(
                        conn,
                        rid,
                        text or "kuch bhi",
                        filters=f,
                        limit=20,
                        mode=mode,
                        embedder=embedder,
                    )
                    for hit in result.hits:
                        assert broken(facts[hit.item.slug], result.filters) == [], (f, text, mode)
                        assert broken(facts[hit.item.slug], f) == [], (f, text, mode)


async def test_contradictory_filters_return_nothing(
    engine: AsyncEngine, rid: UUID, embedder: HashEmbedder
) -> None:
    async with engine.connect() as conn:
        result = await search(
            conn, rid, "non veg starter", filters=Filters(veg=True), embedder=embedder
        )
    assert result.filters.contradictory
    assert result.hits == ()


async def test_sold_out_dish_drops_out_of_search_but_resolve_names_it(api: Api) -> None:
    async def slugs(query: str) -> list[str]:
        resp = await api.post("/menu/search", {"query": query})
        assert resp.status_code == 200, resp.text
        return [h["slug"] for h in resp.json()["hits"]]

    assert (await slugs("kheer"))[0] == "kheer"
    kheer = await api.item("kheer")
    resp = await api.patch(
        f"/menu/items/{kheer['id']}/availability", {"available": False}, caller="gateway"
    )
    assert resp.status_code == 200
    assert "kheer" not in await slugs("kheer")

    resolved = (await api.post("/menu/resolve", {"text": "kheer"})).json()
    assert resolved["status"] == "matched"
    assert resolved["candidates"][0]["slug"] == "kheer"
    assert resolved["candidates"][0]["available"] is False


# ---------- ranking ----------


class AdversarialEmbedder(HashEmbedder):
    """Points every query at one fixed dish's vector."""

    def __init__(self, target: Vector) -> None:
        super().__init__()
        self.target = target

    async def embed_query(self, text: str) -> Vector:
        return self.target


async def test_exact_name_is_never_outranked_by_vectors(
    engine: AsyncEngine, rid: UUID, embedder: HashEmbedder
) -> None:
    async with engine.connect() as conn:
        kheer: Vector = list(
            (
                await conn.execute(
                    select(menu_items.c.embedding).where(menu_items.c.slug == "kheer")
                )
            ).scalar_one()
        )
        adversary = AdversarialEmbedder(kheer)
        for text, slug in [
            ("butter chicken", "butter-chicken"),
            ("chicken tikka", "chicken-tikka"),
            ("murgh makhani", "butter-chicken"),
            ("पनीर टिक्का", "paneer-tikka"),
        ]:
            result = await search(conn, rid, text, mode=Mode.HYBRID, embedder=adversary)
            assert result.hits[0].item.slug == slug, text
            assert any(
                r.kind in {"name", "alias"} and r.score == 1.0 for r in result.hits[0].reasons
            )


@pytest.mark.parametrize(
    ("text", "slug"),
    [
        ("panner tika", "paneer-tikka"),
        ("dal makhni", "dal-makhani"),
        ("बटर नान", "butter-naan"),
        ("do plate chole masala", "chole-masala"),
        ("chicken लॉलीपॉप", "chicken-lollipop"),
    ],
)
async def test_lexical_search_finds_misspelled_and_devanagari_names(
    engine: AsyncEngine, rid: UUID, text: str, slug: str
) -> None:
    async with engine.connect() as conn:
        result = await search(conn, rid, text, mode=Mode.LEXICAL)
    assert result.hits[0].item.slug == slug


async def test_constraint_only_query_browses_the_filtered_menu(
    engine: AsyncEngine, rid: UUID
) -> None:
    async with engine.connect() as conn:
        result = await search(conn, rid, "kuch bina pyaaz-lehsun ka", limit=20)
    assert result.filters.jain_only
    assert result.hits
    assert all(h.item.is_jain for h in result.hits)
    assert result.hits[0].reasons[0].kind == "filter"


class BrokenEmbedder(HashEmbedder):
    async def embed_query(self, text: str) -> Vector:
        raise EmbedderError("provider down")


async def test_failing_embedder_degrades_to_lexical(
    engine: AsyncEngine, rid: UUID, embedder: HashEmbedder
) -> None:
    async with engine.connect() as conn:
        result = await search(conn, rid, "butter chicken", embedder=BrokenEmbedder())
        res = await resolve(conn, rid, "butter chicken", embedder=BrokenEmbedder())
    assert result.mode is Mode.LEXICAL
    assert result.hits[0].item.slug == "butter-chicken"
    assert any("vector ranking off" in n for n in result.notes)
    assert res.status is Status.MATCHED


# ---------- embeddings ----------


async def test_refresh_embeds_only_changed_dishes(engine: AsyncEngine, rid: UUID) -> None:
    emb = HashEmbedder()
    async with engine.begin() as conn:
        first = await refresh_embeddings(conn, rid, emb)
    total = first.embedded
    assert total == len(await menu_facts_connless(engine))
    async with engine.begin() as conn:
        again = await refresh_embeddings(conn, rid, emb)
    assert (again.embedded, again.unchanged) == (0, total)
    assert emb.calls == total

    async with engine.begin() as conn:
        await conn.execute(
            update(menu_items)
            .where(menu_items.c.slug == "kheer")
            .values(description="Rice slow-cooked in milk with saffron and pistachio.")
        )
        await refresh_search_index(conn, rid)
    # Stale until re-embedded: the vector path must not use kheer's old vector.
    async with engine.connect() as conn:
        result = await search(conn, rid, "kheer", mode=Mode.VECTOR, limit=20, embedder=emb)
    assert "kheer" not in [h.item.slug for h in result.hits]

    async with engine.begin() as conn:
        third = await refresh_embeddings(conn, rid, emb)
    assert third.embedded == 1
    assert emb.calls == total + 1

    other = HashEmbedder(model_id="fake/hash@2")  # a model change re-embeds everything
    async with engine.begin() as conn:
        switched = await refresh_embeddings(conn, rid, other)
    assert switched.embedded == total


async def menu_facts_connless(engine: AsyncEngine) -> dict[str, Any]:
    async with engine.connect() as conn:
        return await menu_facts(conn)


# ---------- resolve ----------


@pytest.mark.parametrize(
    ("text", "status", "first"),
    [
        ("butter chicken", Status.MATCHED, "butter-chicken"),
        ("बटर चिकन", Status.MATCHED, "butter-chicken"),
        ("butar chikan", Status.AMBIGUOUS, "butter-chicken"),
        ("galik nan", Status.AMBIGUOUS, None),
        ("chicken", Status.AMBIGUOUS, None),
        ("xyzzy qwerty", Status.NO_MATCH, None),
    ],
)
async def test_resolve_statuses(
    engine: AsyncEngine, rid: UUID, text: str, status: Status, first: str | None
) -> None:
    async with engine.connect() as conn:
        res = await resolve(conn, rid, text)
    assert res.status is status
    if first is not None:
        assert res.candidates[0].item.slug == first
    if status is Status.AMBIGUOUS:
        assert len(res.candidates) >= 1


async def test_misheard_garlic_naan_is_offered_not_replaced(engine: AsyncEngine, rid: UUID) -> None:
    """A partial name inside a misheard fragment ("nan" in "galik nan") must
    never become a confident match for plain naan."""
    async with engine.connect() as conn:
        res = await resolve(conn, rid, "गालिक नान")
    assert res.status is Status.AMBIGUOUS
    assert "garlic-naan" in [c.item.slug for c in res.candidates]


# ---------- API ----------


async def test_search_api_shape(api: Api) -> None:
    resp = await api.post(
        "/menu/search",
        {"query": "mujhe nuts se allergy hai, koi dessert", "filters": {"max_spice": 1}},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["filters"]["exclude_allergens"] == ["nuts"]
    assert body["filters"]["max_spice"] == 1
    assert body["constraints"][0]["kind"] == "allergen"
    assert body["notices"] == [ALLERGEN_NOTICE]
    assert [h["slug"] for h in body["hits"]] == ["gulab-jamun"]
    hit = body["hits"][0]
    assert {"item_id", "slug", "name_en", "name_hi", "price_paise", "available", "reasons"} <= set(
        hit
    )
    assert type(hit["price_paise"]) is int


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "x" * 301},
        {"query": "paneer", "limit": 0},
        {"query": "paneer", "filters": {"max_spice": 4}},
        {"query": "paneer", "filters": {"exclude_allergens": ["onion"]}},
        {"query": "paneer", "mode": "magic"},
    ],
)
async def test_search_api_rejects_bad_input(api: Api, body: dict[str, Any]) -> None:
    assert (await api.post("/menu/search", body)).status_code == 422


async def test_search_and_resolve_need_a_known_caller(api: Api) -> None:
    for path, body in (
        ("/menu/search", {"query": "paneer"}),
        ("/menu/resolve", {"text": "paneer"}),
    ):
        assert (await api.client.post(path, json=body)).status_code == 401
        for caller in ("gateway", "mcp", "agent", "voice"):
            assert (await api.post(path, body, caller=caller)).status_code == 200
