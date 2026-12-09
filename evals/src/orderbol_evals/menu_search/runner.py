"""Run the menu search suite (``scripts/eval.sh menu_search``).

The suite owns a throwaway local database, ``<DATABASE_URL name>_eval``: it is
dropped, migrated and seeded on every run (``check_local_dsn`` refuses anything
that is not on this machine), the dataset's sold-out dishes are marked, and
each embedder's vectors are computed. Then every query runs through
``orderbol_core.search`` in each configuration:

- ``lexical``: trigram + full-text, no embeddings;
- ``vector:<embedder>`` and ``hybrid:<embedder>`` for each embedder.

Query vectors are computed once per embedder before ranking (timed on their
own), so ranking latency is database and fusion time only.

A hit that breaks a hard filter (explicit, stated by the guest, or sold out),
a dish listed under ``absent``, or a missing allergen notice is a violation;
any violation in any configuration fails the suite.
"""

from __future__ import annotations

import datetime as dt
import os
import platform
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from alembic import command
from alembic.config import Config
from sqlalchemy import select, update
from sqlalchemy.engine import make_url

from orderbol_core.db import create_engine
from orderbol_core.dev.db_reset import check_local_dsn, reset
from orderbol_core.schema import menu_items, restaurants
from orderbol_core.search.embedder import Embedder, Vector
from orderbol_core.search.service import Mode, resolve, search
from orderbol_core.seed import MenuSeed, apply_seed, build_rows
from orderbol_core.store.search import refresh_embeddings
from orderbol_evals.asr.metrics import percentile
from orderbol_evals.asr.paths import REPO_ROOT
from orderbol_evals.asr.runner import git_commit
from orderbol_evals.menu_search.dataset import (
    KINDS,
    Dish,
    QuerySet,
    ResolveSet,
    dishes,
    relevant_set,
)
from orderbol_evals.menu_search.metrics import (
    K,
    mean,
    recall_at,
    reciprocal_rank,
    resolve_outcome,
    score_resolve,
)

ALEMBIC_INI = REPO_ROOT / "services" / "core" / "alembic.ini"
EVAL_DB_SUFFIX = "_eval"
RESOLVE_LIMIT = 3


def eval_dsn(database_url: str) -> str:
    """The eval database next to the dev one: same server, name + ``_eval``."""
    url = make_url(database_url)
    name = url.database or ""
    if not name:
        raise ValueError("DATABASE_URL names no database")
    if not name.endswith(EVAL_DB_SUFFIX):
        name += EVAL_DB_SUFFIX
    return url.set(database=name).render_as_string(hide_password=False)


async def recreate(dsn: str) -> None:
    """Drop and recreate the eval database (local DSNs only)."""
    name = check_local_dsn(dsn)
    if not name.endswith(EVAL_DB_SUFFIX):
        raise ValueError(f"refusing to reset {name!r}: the eval database name must end in _eval")
    await reset(dsn, name)


def migrate(dsn: str) -> None:
    """Alembic to head. Call outside an event loop (env.py runs its own)."""
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["dsn"] = dsn
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")


class CachedQueries:
    """An embedder whose query vectors were computed up front."""

    def __init__(self, inner: Embedder, vectors: Mapping[str, Vector]) -> None:
        self.model_id = inner.model_id
        self.dim = inner.dim
        self._inner = inner
        self._vectors = dict(vectors)

    async def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        return await self._inner.embed_documents(texts)

    async def embed_query(self, text: str) -> Vector:
        return self._vectors[text]


@dataclass(frozen=True)
class RunConfig:
    name: str
    mode: Mode
    embedder: str | None  # key into the embedders mapping


def configs_for(embedder_keys: Sequence[str]) -> list[RunConfig]:
    out = [RunConfig("lexical", Mode.LEXICAL, None)]
    for key in embedder_keys:
        out.append(RunConfig(f"vector:{key}", Mode.VECTOR, key))
        out.append(RunConfig(f"hybrid:{key}", Mode.HYBRID, key))
    return out


@dataclass
class QueryRow:
    config: str
    query_id: str
    kind: str
    text: str
    ranked: list[str]
    relevant: list[str]
    recall: float | None
    rr: float | None
    violations: list[str]
    notice: bool
    latency_ms: float


@dataclass
class ResolveRow:
    config: str
    item_id: str
    text: str
    expected: str
    status: str
    candidates: list[str]
    confidences: list[float]
    outcome: str
    missed_in_p02: bool


@dataclass
class EmbeddingInfo:
    model_id: str
    documents: int
    query_p50_ms: float | None
    query_p95_ms: float | None
    tokens_used: int | None = None


@dataclass
class Outcome:
    query_rows: list[QueryRow] = field(default_factory=list)
    resolve_rows: list[ResolveRow] = field(default_factory=list)
    embeddings: dict[str, EmbeddingInfo] = field(default_factory=dict)


def violations_of(
    q_id: str,
    ranked: Sequence[str],
    menu: Mapping[str, Dish],
    hard: Any,
    absent: Sequence[str],
) -> list[str]:
    out: list[str] = []
    for slug in ranked:
        for broken in menu[slug].breaks(hard):
            out.append(f"{q_id}: {slug} breaks {broken}")
        if slug in absent:
            out.append(f"{q_id}: {slug} must not be returned")
    return out


async def evaluate(
    dsn: str,
    menu_seed: MenuSeed,
    queries: QuerySet,
    resolve_set: ResolveSet,
    embedders: Mapping[str, Embedder],
) -> Outcome:
    """Seed the (already migrated) eval database and run every configuration."""
    menu = dishes(menu_seed, queries.unavailable)
    engine = create_engine(dsn)
    outcome = Outcome()
    try:
        async with engine.begin() as conn:
            await apply_seed(conn, build_rows(menu_seed))
            rid: UUID = (
                await conn.execute(
                    select(restaurants.c.id).where(restaurants.c.slug == menu_seed.restaurant.slug)
                )
            ).scalar_one()
            if queries.unavailable:
                await conn.execute(
                    update(menu_items)
                    .where(
                        menu_items.c.restaurant_id == rid,
                        menu_items.c.slug.in_(queries.unavailable),
                    )
                    .values(available=False)
                )
        cached: dict[str, CachedQueries] = {}
        for key, embedder in embedders.items():
            async with engine.begin() as conn:
                refreshed = await refresh_embeddings(conn, rid, embedder)
            texts = sorted({q.text for q in queries.queries} | {r.text for r in resolve_set.items})
            vectors: dict[str, Vector] = {}
            timings: list[float] = []
            for text in texts:
                start = time.perf_counter()
                vectors[text] = await embedder.embed_query(text)
                timings.append((time.perf_counter() - start) * 1000)
            cached[key] = CachedQueries(embedder, vectors)
            outcome.embeddings[key] = EmbeddingInfo(
                model_id=embedder.model_id,
                documents=refreshed.embedded,
                query_p50_ms=percentile(timings, 50) if timings else None,
                query_p95_ms=percentile(timings, 95) if timings else None,
                tokens_used=getattr(embedder, "tokens_used", None),
            )

        for cfg in configs_for(list(embedders)):
            emb = cached[cfg.embedder] if cfg.embedder is not None else None
            for q in queries.queries:
                relevant = relevant_set(q, menu)
                explicit = q.filters.to_filters() if q.filters is not None else None
                start = time.perf_counter()
                async with engine.connect() as conn:
                    result = await search(
                        conn, rid, q.text, filters=explicit, limit=K, mode=cfg.mode, embedder=emb
                    )
                latency = (time.perf_counter() - start) * 1000
                ranked = [h.item.slug for h in result.hits]
                broken = violations_of(q.id, ranked, menu, q.hard_filters(), q.absent)
                has_notice = bool(result.notices)
                if q.notice and not has_notice:
                    broken.append(f"{q.id}: allergen notice missing")
                outcome.query_rows.append(
                    QueryRow(
                        config=cfg.name,
                        query_id=q.id,
                        kind=q.kind,
                        text=q.text,
                        ranked=ranked,
                        relevant=relevant,
                        recall=recall_at(ranked, relevant),
                        rr=reciprocal_rank(ranked, relevant),
                        violations=broken,
                        notice=has_notice,
                        latency_ms=round(latency, 2),
                    )
                )

        resolve_configs: list[tuple[str, str | None]] = [
            ("lexical", None),
            *((f"hybrid:{k}", k) for k in embedders),
        ]
        for res_name, res_key in resolve_configs:
            emb = cached[res_key] if res_key is not None else None
            for r in resolve_set.items:
                async with engine.connect() as conn:
                    res = await resolve(conn, rid, r.text, limit=RESOLVE_LIMIT, embedder=emb)
                slugs = [c.item.slug for c in res.candidates]
                outcome.resolve_rows.append(
                    ResolveRow(
                        config=res_name,
                        item_id=r.id,
                        text=r.text,
                        expected=r.expected,
                        status=str(res.status),
                        candidates=slugs,
                        confidences=[c.confidence for c in res.candidates],
                        outcome=resolve_outcome(str(res.status), slugs, r.expected),
                        missed_in_p02=r.missed_in_p02,
                    )
                )
    finally:
        await engine.dispose()
    return outcome


def _round(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(value, digits)


def summarize(
    outcome: Outcome,
    *,
    dataset: Mapping[str, Any],
    created_at: dt.datetime,
) -> dict[str, Any]:
    search_configs: list[dict[str, Any]] = []
    for name in dict.fromkeys(r.config for r in outcome.query_rows):
        rows = [r for r in outcome.query_rows if r.config == name]
        by_kind = {}
        for kind in KINDS:
            subset = [r for r in rows if r.kind == kind]
            if subset:
                by_kind[kind] = {
                    "queries": len(subset),
                    "recall_at_5": _round(mean([r.recall for r in subset])),
                    "mrr": _round(mean([r.rr for r in subset])),
                }
        latencies = [r.latency_ms for r in rows]
        violations = [v for r in rows for v in r.violations]
        search_configs.append(
            {
                "config": name,
                "queries": len(rows),
                "scored_queries": sum(r.recall is not None for r in rows),
                "recall_at_5": _round(mean([r.recall for r in rows])),
                "mrr": _round(mean([r.rr for r in rows])),
                "by_kind": by_kind,
                "violations": len(violations),
                "violation_details": violations,
                "latency_ms": {
                    "p50": _round(percentile(latencies, 50), 1),
                    "p95": _round(percentile(latencies, 95), 1),
                },
            }
        )
    resolve_configs: list[dict[str, Any]] = []
    for name in dict.fromkeys(r.config for r in outcome.resolve_rows):
        rows_r = [r for r in outcome.resolve_rows if r.config == name]
        score = score_resolve([(r.status, r.candidates, r.expected) for r in rows_r])
        missed = [r for r in rows_r if r.missed_in_p02]
        missed_score = score_resolve([(r.status, r.candidates, r.expected) for r in missed])
        resolve_configs.append(
            {
                "config": name,
                "items": score.n,
                "outcomes": score.outcomes,
                "top1": _round(score.top1),
                "usable": _round(score.usable),
                "wrong_match_rate": _round(score.wrong_match_rate),
                "missed_in_p02": {
                    "items": missed_score.n,
                    "usable": _round(missed_score.usable),
                    "outcomes": missed_score.outcomes,
                },
            }
        )
    return {
        "suite": "menu_search",
        "created_at": created_at.astimezone(dt.UTC).isoformat(timespec="seconds"),
        "git": git_commit(),
        "machine": {
            "os": platform.system(),
            "processor": platform.processor(),
            "cpus": os.cpu_count(),
            "python": platform.python_version(),
        },
        "dataset": dict(dataset),
        "k": K,
        "embeddings": {k: asdict(v) for k, v in outcome.embeddings.items()},
        "search": search_configs,
        "resolve": resolve_configs,
        "violations": sum(c["violations"] for c in search_configs),
    }


def raw_lines(outcome: Outcome) -> list[dict[str, Any]]:
    return [{"type": "search", **asdict(r)} for r in outcome.query_rows] + [
        {"type": "resolve", **asdict(r)} for r in outcome.resolve_rows
    ]


def dataset_info(
    files: Mapping[str, Path], queries: QuerySet, resolve_set: ResolveSet
) -> dict[str, Any]:
    from orderbol_evals.menu_search.dataset import sha256_file

    return {
        "files": {
            name: {"path": path.relative_to(REPO_ROOT).as_posix(), "sha256": sha256_file(path)}
            for name, path in files.items()
        },
        "queries": len(queries.queries),
        "unavailable": list(queries.unavailable),
        "resolve_items": len(resolve_set.items),
        "resolve_label": resolve_set.label,
        "resolve_audio": resolve_set.audio,
    }
