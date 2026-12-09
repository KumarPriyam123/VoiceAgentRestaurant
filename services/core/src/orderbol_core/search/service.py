"""Menu search and dish resolution.

``search``: hard filters (explicit, plus those read from the guest's words) go
into SQL first; then up to three ranked lists over what is left are fused with
Reciprocal Rank Fusion:

1. trigram: names, aliases and tags that look like the query (pg_trgm);
2. full text: menu words (names, description, tags) shared with the query;
3. vector: nearest embeddings (when an embedder is configured).

An item whose name or alias *is* the query (after folding) is pinned above the
fused list, so a vector neighbour can never outrank the exact dish the guest
named ("chicken tikka" is never answered with "chicken tikka masala").

``resolve``: maps a transcript fragment to the dish it names. Confidence comes
from trigram evidence on names and aliases only; an embedding alone may suggest
a candidate but never produces a confident match. Close calls come back as
``ambiguous`` with candidates, so the agent asks the guest.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.search.constraints import (
    ALLERGEN_NOTICE,
    Constraint,
    Filters,
    parse_constraints,
)
from orderbol_core.search.embedder import Embedder, EmbedderError, Vector
from orderbol_core.search.fusion import rrf
from orderbol_core.search.normalize import content_tokens, fold_tokens
from orderbol_core.store import search as store
from orderbol_core.store.search import TermHit

log = logging.getLogger(__name__)

POOL = 50  # candidates per list before fusion

# Term scores (0..1). DECISIONS (P03).
# A whole name/alias inside a longer query scores 0.50-0.95 by the share of the
# query's words it explains: "nan" inside "galik nan" explains half of it.
CONTAINED_BASE = 0.5
CONTAINED_SPAN = 0.45
FUZZY_CAP = 0.85  # misspelled match; may beat a contained alias, never an exact one
TAG_WEIGHT = 0.5  # category and diet words count half as much as names

# Resolve thresholds. DECISIONS (P03).
MATCH_MIN = 0.75
MATCH_MARGIN = 0.1
CANDIDATE_MIN = 0.45
CANDIDATE_BAND = 0.2


class Mode(StrEnum):
    HYBRID = "hybrid"
    LEXICAL = "lexical"
    VECTOR = "vector"


class Status(StrEnum):
    MATCHED = "matched"
    AMBIGUOUS = "ambiguous"
    NO_MATCH = "no_match"


@dataclass(frozen=True, slots=True)
class Reason:
    kind: str  # name | alias | tag | text | semantic | filter
    matched: str | None
    score: float


@dataclass(frozen=True, slots=True)
class Hit:
    item: Any  # store.search.items_by_id row
    score: float
    reasons: tuple[Reason, ...]


@dataclass(frozen=True, slots=True)
class SearchResult:
    mode: Mode
    filters: Filters
    constraints: tuple[Constraint, ...]
    hits: tuple[Hit, ...]
    notices: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Candidate:
    item: Any  # store.search.items_by_id row
    confidence: float
    reasons: tuple[Reason, ...]


@dataclass(frozen=True, slots=True)
class Resolution:
    status: Status
    mode: Mode
    candidates: tuple[Candidate, ...]
    notes: tuple[str, ...] = field(default=())


def term_score(hit: TermHit, query: str) -> float:
    """How strongly one menu term matches the folded query (0..1)."""
    if hit.folded == query:
        score = 1.0
    elif f" {hit.folded} " in f" {query} ":
        share = len(hit.folded.split()) / len(query.split())
        score = CONTAINED_BASE + CONTAINED_SPAN * share
    else:
        coverage = min(1.0, len(hit.folded) / max(1, len(query)))
        whole = max(hit.similarity, hit.word_similarity * (0.4 + 0.6 * coverage))
        score = min(FUZZY_CAP, max(whole, aligned(hit.folded, query)))
    return score * (TAG_WEIGHT if hit.kind == "tag" else 1.0)


def _trigrams(word: str) -> set[str]:
    padded = f"  {word} "  # pg_trgm pads each word the same way
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def word_sim(a: str, b: str) -> float:
    """pg_trgm similarity of two single words."""
    if a == b:
        return 1.0
    ta, tb = _trigrams(a), _trigrams(b)
    return len(ta & tb) / len(ta | tb)


def aligned(term: str, query: str) -> float:
    """Word-by-word fit: how much of the query the term explains, weighted by
    how much of the term the query covers. An exact word ("panir" in "palak
    panir") beats a look-alike word ("pani"); a partial name ("nan") explains
    less of "galik nan" than "garlik nan" does."""
    q, t = query.split(), term.split()
    if not q or not t:
        return 0.0
    explained = sum(max(word_sim(w, x) for x in t) for w in q) / len(q)
    covered = sum(max(word_sim(x, w) for w in q) for x in t) / len(t)
    return explained * (0.6 + 0.4 * covered)


def best_terms(hits: Sequence[TermHit], query: str) -> dict[UUID, tuple[float, TermHit]]:
    best: dict[UUID, tuple[float, TermHit]] = {}
    for hit in hits:
        score = term_score(hit, query)
        if hit.item_id not in best or score > best[hit.item_id][0]:
            best[hit.item_id] = (score, hit)
    return best


def _ranked(best: dict[UUID, tuple[float, TermHit]]) -> list[UUID]:
    return [k for k, _ in sorted(best.items(), key=lambda kv: -kv[1][0])]


async def search(
    conn: AsyncConnection,
    restaurant_id: UUID,
    query: str,
    *,
    filters: Filters | None = None,
    limit: int = 5,
    mode: Mode = Mode.HYBRID,
    embedder: Embedder | None = None,
) -> SearchResult:
    parsed = parse_constraints(query)
    effective = (filters or Filters()).merge(parsed.filters)
    words = content_tokens(parsed.tokens, drop=parsed.consumed)
    q = " ".join(words)
    notes = list(parsed.notes)
    query_vector: Vector | None = None
    if mode is not Mode.LEXICAL:
        query_vector, why = await _query_vector(embedder, query)
        if query_vector is None:
            notes.append(why)
            mode = Mode.LEXICAL

    reasons: dict[UUID, list[Reason]] = {}
    lists: list[list[UUID]] = []
    pinned: list[UUID] = []

    if mode in (Mode.LEXICAL, Mode.HYBRID):
        best = best_terms(await store.trigram_candidates(conn, restaurant_id, q, effective), q)
        trigram = _ranked(best)[:POOL]
        for item_id, (score, hit) in best.items():
            reasons.setdefault(item_id, []).append(Reason(hit.kind, hit.term, round(score, 3)))
            if score >= 1.0 and hit.kind != "tag":
                pinned.append(item_id)
        fulltext = await store.fulltext_candidates(conn, restaurant_id, words, effective, POOL)
        for item_id, rank, found in fulltext:
            reasons.setdefault(item_id, []).append(Reason("text", " ".join(found), round(rank, 3)))
        lists += [trigram, [i for i, _, _ in fulltext]]

    if query_vector is not None and embedder is not None:
        vector = await store.vector_candidates(
            conn,
            restaurant_id,
            query_vector,
            embedder.model_id,
            effective,
            POOL,
        )
        for item_id, distance in vector:
            reasons.setdefault(item_id, []).append(
                Reason("semantic", None, round(1.0 - distance, 3))
            )
        lists.append([i for i, _ in vector])

    fused = rrf(lists)
    if not fused and not q and mode is not Mode.VECTOR:
        # No dish words left ("kuch bina pyaaz-lehsun ka"): the filters are the request.
        browse = await store.browse(conn, restaurant_id, effective, limit)
        fused = [(item_id, 0.0) for item_id in browse]
        for item_id in browse:
            reasons[item_id] = [Reason("filter", None, 0.0)]
    order = list(pinned) + [i for i, _ in fused if i not in pinned]
    scores = dict(fused)
    top = order[:limit]
    items = await store.items_by_id(conn, restaurant_id, top)
    hits = tuple(
        Hit(
            item=items[i],
            score=round(scores.get(i, 0.0) + (1.0 if i in pinned else 0.0), 5),
            reasons=tuple(sorted(reasons.get(i, []), key=lambda r: -r.score)[:3]),
        )
        for i in top
        if i in items
    )
    notices = (ALLERGEN_NOTICE,) if effective.exclude_allergens or parsed.allergy_mentioned else ()
    return SearchResult(mode, effective, parsed.constraints, hits, notices, tuple(notes))


async def resolve(
    conn: AsyncConnection,
    restaurant_id: UUID,
    fragment: str,
    *,
    limit: int = 3,
    embedder: Embedder | None = None,
) -> Resolution:
    """Which dish does this transcript fragment name? Sold-out dishes included,
    flagged by ``available``, so the agent can say so instead of substituting."""
    q = " ".join(content_tokens(fold_tokens(fragment)))
    anything = Filters(available_only=False)
    notes: list[str] = []
    query_vector: Vector | None = None
    if q:
        query_vector, why = await _query_vector(embedder, fragment)
        if query_vector is None:
            notes.append(why)
    mode = Mode.HYBRID if query_vector is not None else Mode.LEXICAL
    best = best_terms(
        await store.trigram_candidates(conn, restaurant_id, q, anything, kinds=("name", "alias")),
        q,
    )
    semantic: list[tuple[UUID, float]] = []
    if query_vector is not None and embedder is not None:
        semantic = await store.vector_candidates(
            conn,
            restaurant_id,
            query_vector,
            embedder.model_id,
            anything,
            POOL,
        )
    fused = dict(rrf([_ranked(best), [i for i, _ in semantic]]))
    cosine = {i: 1.0 - d for i, d in semantic}

    def confidence(item_id: UUID) -> float:
        return best[item_id][0] if item_id in best else 0.0

    order = sorted(fused, key=lambda i: (-confidence(i), -fused[i]))
    status, keep = _status(order, confidence)
    if status is Status.NO_MATCH:
        keep = order[:limit]  # suggestions only
    chosen = keep[:limit]
    items = await store.items_by_id(conn, restaurant_id, chosen)
    candidates: list[Candidate] = []
    for i in chosen:
        why: list[Reason] = []
        if i in best:
            score, hit = best[i]
            why.append(Reason(hit.kind, hit.term, round(score, 3)))
        if i in cosine:
            why.append(Reason("semantic", None, round(cosine[i], 3)))
        candidates.append(Candidate(items[i], round(confidence(i), 3), tuple(why)))
    return Resolution(status, mode, tuple(candidates), tuple(notes))


async def _query_vector(embedder: Embedder | None, text: str) -> tuple[Vector | None, str]:
    """The query's vector, or None and why. A failing embedder (model missing,
    provider down) degrades search to lexical; it never fails the request."""
    if embedder is None:
        return None, "no embedder configured: vector ranking off"
    try:
        return await embedder.embed_query(text), ""
    except EmbedderError as exc:
        log.warning("query embedding failed, lexical only: %s", exc)
        return None, "embedding unavailable: vector ranking off"


def _status(order: list[UUID], confidence: Any) -> tuple[Status, list[UUID]]:
    if not order or confidence(order[0]) < CANDIDATE_MIN:
        return Status.NO_MATCH, []
    top = confidence(order[0])
    second = confidence(order[1]) if len(order) > 1 else 0.0
    if top >= MATCH_MIN and second <= top - MATCH_MARGIN:
        return Status.MATCHED, order[:1]
    close = [i for i in order if confidence(i) >= max(CANDIDATE_MIN, top - CANDIDATE_BAND)]
    return Status.AMBIGUOUS, close
