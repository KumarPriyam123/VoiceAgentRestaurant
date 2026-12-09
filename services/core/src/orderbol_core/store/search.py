"""Menu search in SQL: index maintenance and the three candidate lists.

Every candidate query applies the hard filters in its ``WHERE`` clause, before
anything is ranked, so a dish that breaks a filter is never a candidate (P03
failure mode). Availability is read live from ``menu_items.available``; there
is no cache, so a dish staff mark sold out is gone from the very next search.

pg_trgm and pgvector functions are called unqualified: both extensions live in
the database's default schema (migration 0002).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Text,
    bindparam,
    delete,
    false,
    func,
    insert,
    literal,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.schema import menu_categories, menu_items, menu_search_terms
from orderbol_core.search.constraints import Filters
from orderbol_core.search.documents import ItemText, doc_hash, embedding_text, search_text, terms
from orderbol_core.search.embedder import Embedder

# A term must reach this trigram similarity (whole term, or term inside the
# query) to be a candidate at all. DECISIONS (P03): trigram threshold.
TRIGRAM_FLOOR = 0.3


# ---------- index maintenance ----------


async def load_item_texts(conn: AsyncConnection, restaurant_id: UUID) -> dict[UUID, ItemText]:
    rows = await conn.execute(
        select(
            menu_items.c.id,
            menu_items.c.name_en,
            menu_items.c.name_hi,
            menu_items.c.aliases,
            menu_items.c.description,
            menu_items.c.is_veg,
            menu_items.c.is_jain,
            menu_items.c.spice_level,
            menu_categories.c.name_en.label("category_en"),
            menu_categories.c.name_hi.label("category_hi"),
            menu_categories.c.tags.label("category_tags"),
        )
        .join(menu_categories, menu_categories.c.id == menu_items.c.category_id)
        .where(menu_items.c.restaurant_id == restaurant_id)
    )
    return {
        r.id: ItemText(
            name_en=r.name_en,
            name_hi=r.name_hi,
            aliases=tuple(r.aliases),
            description=r.description,
            category_en=r.category_en,
            category_hi=r.category_hi,
            category_tags=tuple(r.category_tags),
            is_veg=r.is_veg,
            is_jain=r.is_jain,
            spice_level=r.spice_level,
        )
        for r in rows
    }


async def refresh_search_index(conn: AsyncConnection, restaurant_id: UUID) -> int:
    """Rebuild search terms, full-text words and doc hashes from the menu.

    Cheap (no model): the seed calls it on every run. Returns the item count.
    """
    texts = await load_item_texts(conn, restaurant_id)
    if not texts:
        return 0
    await conn.execute(delete(menu_search_terms).where(menu_search_terms.c.item_id.in_(texts)))
    term_rows = [
        {"item_id": item_id, "kind": t.kind, "term": t.term, "folded": t.folded}
        for item_id, item in texts.items()
        for t in terms(item)
    ]
    await conn.execute(insert(menu_search_terms), term_rows)
    await conn.execute(
        update(menu_items)
        .where(menu_items.c.id == bindparam("item_id"))
        .values(search_text=bindparam("st"), doc_hash=bindparam("dh")),
        [
            {"item_id": item_id, "st": search_text(item), "dh": doc_hash(item)}
            for item_id, item in texts.items()
        ],
    )
    return len(texts)


@dataclass(frozen=True, slots=True)
class EmbeddingRefresh:
    model_id: str
    embedded: int
    unchanged: int


async def refresh_embeddings(
    conn: AsyncConnection, restaurant_id: UUID, embedder: Embedder
) -> EmbeddingRefresh:
    """Embed only items whose text (or the model) changed since their last embedding."""
    texts = await load_item_texts(conn, restaurant_id)
    current = await conn.execute(
        select(
            menu_items.c.id, menu_items.c.embedding_model, menu_items.c.embedding_doc_hash
        ).where(menu_items.c.restaurant_id == restaurant_id)
    )
    stale: list[tuple[UUID, str]] = []
    for row in current:
        h = doc_hash(texts[row.id])
        if row.embedding_model != embedder.model_id or row.embedding_doc_hash != h:
            stale.append((row.id, h))
    if stale:
        vectors = await embedder.embed_documents([embedding_text(texts[i]) for i, _ in stale])
        await conn.execute(
            update(menu_items)
            .where(menu_items.c.id == bindparam("item_id"))
            .values(
                embedding=bindparam("vec"),
                embedding_model=bindparam("model"),
                embedding_doc_hash=bindparam("dh"),
                doc_hash=bindparam("dh"),
            ),
            [
                {"item_id": i, "vec": v, "model": embedder.model_id, "dh": h}
                for (i, h), v in zip(stale, vectors, strict=True)
            ],
        )
    return EmbeddingRefresh(embedder.model_id, len(stale), len(texts) - len(stale))


# ---------- filters ----------


def filter_clauses(restaurant_id: UUID, filters: Filters) -> list[ColumnElement[bool]]:
    """SQL for every hard filter. Applied before ranking, in every query."""
    m = menu_items.c
    clauses: list[ColumnElement[bool]] = [m.restaurant_id == restaurant_id]
    if filters.contradictory:
        clauses.append(false())
    if filters.available_only:
        clauses.append(m.available.is_(True))
    if filters.veg is True:
        clauses.append(m.is_veg.is_(True))
    elif filters.veg is False:
        clauses.append(m.is_veg.is_(False))
    if filters.jain_only:
        clauses.append(m.is_jain.is_(True))
    if filters.max_spice is not None:
        clauses.append(m.spice_level <= filters.max_spice)
    if filters.categories is not None:
        clauses.append(
            m.category_id.in_(
                select(menu_categories.c.id).where(
                    menu_categories.c.restaurant_id == restaurant_id,
                    menu_categories.c.slug.in_(filters.categories),
                )
            )
        )
    if filters.exclude_allergens:
        clauses.append(
            ~m.allergens_listed.overlap(literal(list(filters.exclude_allergens), ARRAY(Text)))
        )
    return clauses


# ---------- candidate lists ----------


@dataclass(frozen=True, slots=True)
class TermHit:
    item_id: UUID
    kind: str
    term: str
    folded: str
    similarity: float  # whole term vs whole query
    word_similarity: float  # term vs the best-matching stretch of the query


async def trigram_candidates(
    conn: AsyncConnection,
    restaurant_id: UUID,
    query: str,
    filters: Filters,
    kinds: Sequence[str] = ("name", "alias", "tag"),
) -> list[TermHit]:
    """Terms that look like the (folded) query, with pg_trgm scores."""
    if not query:
        return []
    t = menu_search_terms.c
    q = literal(query)
    sim = func.similarity(t.folded, q)
    wsim = func.word_similarity(t.folded, q)
    rows = await conn.execute(
        select(t.item_id, t.kind, t.term, t.folded, sim.label("sim"), wsim.label("wsim"))
        .join(menu_items, menu_items.c.id == t.item_id)
        .where(
            *filter_clauses(restaurant_id, filters),
            t.kind.in_(kinds),
            (sim >= TRIGRAM_FLOOR) | (wsim >= TRIGRAM_FLOOR),
        )
    )
    return [TermHit(r.item_id, r.kind, r.term, r.folded, float(r.sim), float(r.wsim)) for r in rows]


async def fulltext_candidates(
    conn: AsyncConnection,
    restaurant_id: UUID,
    words: Sequence[str],
    filters: Filters,
    limit: int,
) -> list[tuple[UUID, float, list[str]]]:
    """Items whose menu words contain any query word, by ``ts_rank_cd``.

    Words are folded tokens (ASCII letters and digits only), joined with ``|``.
    Returns (item id, rank, query words found in the item).
    """
    words = sorted({w for w in words if w.isalnum() and w.isascii()})
    if not words:
        return []
    tsq = func.to_tsquery(text("'simple'::regconfig"), " | ".join(words))
    rank = func.ts_rank_cd(menu_items.c.search_tsv, tsq)
    rows = await conn.execute(
        select(menu_items.c.id, rank.label("rank"), menu_items.c.search_text)
        .where(*filter_clauses(restaurant_id, filters), menu_items.c.search_tsv.op("@@")(tsq))
        .order_by(rank.desc(), menu_items.c.sort_order)
        .limit(limit)
    )
    out: list[tuple[UUID, float, list[str]]] = []
    for r in rows:
        present = set(r.search_text.split())
        out.append((r.id, float(r.rank), [w for w in words if w in present]))
    return out


async def vector_candidates(
    conn: AsyncConnection,
    restaurant_id: UUID,
    query_vector: Sequence[float],
    model_id: str,
    filters: Filters,
    limit: int,
) -> list[tuple[UUID, float]]:
    """Nearest items by cosine distance, among fresh embeddings of ``model_id``.

    HNSW applies ``WHERE`` after the index scan; iterative scans (pgvector 0.8)
    keep scanning until ``limit`` filtered rows are found.
    """
    await conn.execute(text("SELECT set_config('hnsw.iterative_scan', 'strict_order', true)"))
    m = menu_items.c
    distance = m.embedding.cosine_distance(list(query_vector))
    rows = await conn.execute(
        select(m.id, distance.label("distance"))
        .where(
            *filter_clauses(restaurant_id, filters),
            m.embedding.is_not(None),
            m.embedding_model == model_id,
            m.embedding_doc_hash == m.doc_hash,
        )
        .order_by(distance)
        .limit(limit)
    )
    return [(r.id, float(r.distance)) for r in rows]


async def items_by_id(
    conn: AsyncConnection, restaurant_id: UUID, item_ids: Sequence[UUID]
) -> dict[UUID, Any]:
    """Display facts for hits (read in the same transaction as the ranking)."""
    if not item_ids:
        return {}
    rows = await conn.execute(
        select(
            menu_items.c.id,
            menu_items.c.slug,
            menu_items.c.name_en,
            menu_items.c.name_hi,
            menu_items.c.price_paise,
            menu_items.c.is_veg,
            menu_items.c.is_jain,
            menu_items.c.spice_level,
            menu_items.c.allergens_listed,
            menu_items.c.available,
            menu_categories.c.slug.label("category"),
        )
        .join(menu_categories, menu_categories.c.id == menu_items.c.category_id)
        .where(menu_items.c.restaurant_id == restaurant_id, menu_items.c.id.in_(item_ids))
    )
    return {r.id: r for r in rows}


async def browse(
    conn: AsyncConnection, restaurant_id: UUID, filters: Filters, limit: int
) -> list[UUID]:
    """Items that pass the filters, in menu order (a query with no dish words)."""
    rows = await conn.execute(
        select(menu_items.c.id)
        .join(menu_categories, menu_categories.c.id == menu_items.c.category_id)
        .where(*filter_clauses(restaurant_id, filters))
        .order_by(menu_categories.c.sort_order, menu_items.c.sort_order)
        .limit(limit)
    )
    return [r.id for r in rows]
