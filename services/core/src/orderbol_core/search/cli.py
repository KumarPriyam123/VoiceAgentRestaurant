"""Menu search maintenance (``scripts/search.sh``).

- ``models``: download the pinned multilingual-e5-small weights (asks first).
- ``refresh``: embed every dish whose text or model changed since its last
  embedding, with the configured provider. Unchanged dishes cost nothing.
- ``query TEXT``: print what search and resolve return (a dev aid).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.db import create_engine
from orderbol_core.schema import restaurants
from orderbol_core.search.embedder import (
    E5_REPO,
    E5_REVISION,
    download_e5,
    e5_dir,
    e5_is_downloaded,
)

# Size of the two files at the pinned revision (Hugging Face API, 2026-12-09).
E5_DOWNLOAD_MB = 487

Ask = Callable[[str], str]


def _out(msg: str) -> None:
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def models_root() -> Path:
    # Settings would demand every service secret just to name a folder.
    return Path(os.environ.get("EMBEDDING_MODEL_DIR") or "data/models")


def cmd_models(yes: bool, ask: Ask) -> int:
    root = models_root()
    if e5_is_downloaded(root):
        _out(f"{E5_REPO}@{E5_REVISION[:12]} is present in {e5_dir(root)}")
        return 0
    _out(
        f"Will download {E5_REPO}@{E5_REVISION[:12]} (MIT licence) from huggingface.co: "
        f"onnx/model.onnx and onnx/tokenizer.json, about {E5_DOWNLOAD_MB} MB, into {e5_dir(root)}"
    )
    if not yes and ask("Download? Type yes to continue: ").strip().lower() != "yes":
        sys.stderr.write("cancelled\n")
        return 1
    download_e5(root)
    _out("done")
    return 0


async def _restaurant_id(conn: AsyncConnection, slug: str) -> UUID:
    rid: UUID | None = (
        await conn.execute(select(restaurants.c.id).where(restaurants.c.slug == slug))
    ).scalar_one_or_none()
    if rid is None:
        raise SystemExit(f"restaurant {slug!r} is not seeded")
    return rid


async def refresh() -> int:
    from orderbol_core.main import build_embedder
    from orderbol_core.settings import SearchSettings
    from orderbol_core.store.search import refresh_embeddings, refresh_search_index

    settings = SearchSettings()
    embedder = build_embedder(settings)
    engine = create_engine(settings.database_url)
    try:
        async with engine.begin() as conn:
            rid = await _restaurant_id(conn, settings.restaurant_slug)
            terms = await refresh_search_index(conn, rid)
            if embedder is None:
                _out(f"search index: {terms} terms; no embedder configured, vectors skipped")
                return 0
            result = await refresh_embeddings(conn, rid, embedder)
    finally:
        await engine.dispose()
    _out(
        f"search index: {terms} terms; {result.model_id}: "
        f"{result.embedded} dishes embedded, {result.unchanged} unchanged"
    )
    return 0


async def query(text: str) -> int:
    from orderbol_core.main import build_embedder
    from orderbol_core.search.service import resolve, search
    from orderbol_core.settings import SearchSettings

    settings = SearchSettings()
    embedder = build_embedder(settings)
    engine = create_engine(settings.database_url)
    try:
        async with engine.connect() as conn:
            rid = await _restaurant_id(conn, settings.restaurant_slug)
            found = await search(conn, rid, text, embedder=embedder)
            res = await resolve(conn, rid, text, embedder=embedder)
    finally:
        await engine.dispose()
    _out(f"search ({found.mode}), filters {found.filters}")
    for hit in found.hits:
        why = ", ".join(f"{r.kind}:{r.matched or ''}:{r.score}" for r in hit.reasons)
        _out(f"  {hit.score:8.5f}  {hit.item.slug:24} {why}")
    for note in (*found.notes, *found.notices):
        _out(f"  note: {note}")
    _out(f"resolve: {res.status}")
    for c in res.candidates:
        _out(f"  {c.confidence:5.3f}  {c.item.slug}{'' if c.item.available else ' (sold out)'}")
    return 0


def main(argv: Sequence[str] | None = None, ask: Ask = input) -> int:
    parser = argparse.ArgumentParser(prog="search")
    sub = parser.add_subparsers(dest="command", required=True)
    models = sub.add_parser("models", help="download the pinned embedding model")
    models.add_argument("--yes", action="store_true")
    sub.add_parser("refresh", help="rebuild search terms and embed changed dishes")
    q = sub.add_parser("query", help="show search and resolve results for TEXT")
    q.add_argument("text")
    args = parser.parse_args(argv)
    if args.command == "models":
        return cmd_models(args.yes, ask)
    if args.command == "refresh":
        return asyncio.run(refresh())
    return asyncio.run(query(args.text))


if __name__ == "__main__":
    raise SystemExit(main())
