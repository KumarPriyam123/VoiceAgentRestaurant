"""Runs the scripted conversations through the real stack, in one process:
graph (with a real or fake LLM) → MCP server → core app → the eval database.

Nothing is mocked between the graph and Postgres. The eval database is the
menu-search one (``<DATABASE_URL name>_eval``), recreated by the caller.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

import httpx2
from sqlalchemy import select

from orderbol_agent.checkpoint import open_checkpointer
from orderbol_agent.llm import LLMClient, Models
from orderbol_agent.runner import Agent
from orderbol_core.db import create_engine
from orderbol_core.main import create_app as create_core_app
from orderbol_core.schema import restaurants
from orderbol_core.search.embedder import Embedder
from orderbol_core.seed import SeedRows, apply_seed
from orderbol_core.settings import Settings as CoreSettings
from orderbol_core.store.search import refresh_embeddings, refresh_search_index
from orderbol_evals.agent.dataset import Conversation, Dataset
from orderbol_evals.agent.metrics import ConvResult, TurnRecord
from orderbol_mcp.core_client import CoreClient
from orderbol_mcp.server import build_server
from orderbol_ordering.tools import InProcessMcp

CALLERS = ("gateway", "mcp", "agent", "voice")


async def seed(dsn: str, rows: SeedRows, embedder: Embedder | None) -> None:
    engine = create_engine(dsn)
    try:
        async with engine.begin() as conn:
            await apply_seed(conn, rows)
            rid: UUID = (
                await conn.execute(
                    select(restaurants.c.id).where(restaurants.c.slug == rows.restaurant["slug"])
                )
            ).scalar_one()
            await refresh_search_index(conn, rid)
            if embedder is not None:
                await refresh_embeddings(conn, rid, embedder)
    finally:
        await engine.dispose()


def _final_lines(cart: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not cart:
        return []
    return [
        {"item_id": line["item_id"], "qty": line["qty"], "options": list(line["options"])}
        for line in cart["lines"]
    ]


async def _order_lines(core: CoreClient, order_id: str) -> list[dict[str, Any]]:
    order = await core.order(UUID(order_id))
    return [
        {
            "item_id": line["item_id"],
            "qty": line["qty"],
            "options": [o["slug"] for o in line["options"]],
        }
        for line in order["lines"]
    ]


async def run_conversation(
    agent: Agent,
    core: CoreClient,
    staff: httpx2.AsyncClient,
    conv: Conversation,
    *,
    provider: str,
    thread_id: str,
    item_ids: Mapping[str, str],
    slug_of: Mapping[str, str],
) -> ConvResult:
    result = ConvResult(conv.id, provider)
    for slug in conv.sold_out:
        resp = await staff.patch(
            f"/menu/items/{item_ids[slug]}/availability", json={"available": False}
        )
        resp.raise_for_status()
    order_id: str | None = None
    cart: Mapping[str, Any] | None = None
    try:
        for text in conv.turns:
            start = time.perf_counter()
            out = await agent.run(thread_id, text, channel=conv.channel, table_number=conv.table)
            ms = (time.perf_counter() - start) * 1000
            result.turns.append(TurnRecord(text, out["reply"], out["stage"], out["events"], ms))
            cart = out["cart"]
            for event in out["events"]:
                if event["type"] == "placed" and out.get("order"):
                    order_id = out["order"]["id"]
    except Exception as exc:  # a crashed conversation is a result, not a stop
        result.error = f"{type(exc).__name__}: {exc}"[:500]
    finally:
        for slug in conv.sold_out:
            await staff.patch(
                f"/menu/items/{item_ids[slug]}/availability", json={"available": True}
            )
    lines = await _order_lines(core, order_id) if order_id else _final_lines(cart)
    result.final_lines = [{**line, "item": slug_of[str(line["item_id"])]} for line in lines]
    return result


async def evaluate(
    dsn: str,
    dataset: Dataset,
    rows: SeedRows,
    providers: Mapping[str, tuple[LLMClient, Models]],
    *,
    embedder: Embedder | None,
    run_id: str,
    progress: Callable[[str], None] = lambda _: None,
) -> dict[str, list[ConvResult]]:
    """Seed the (already migrated) eval database and run every conversation per provider."""
    await seed(dsn, rows, embedder)
    tokens = {name: secrets.token_hex(24) for name in CALLERS}
    core_app = create_core_app(
        CoreSettings(
            database_url=dsn,
            internal_token_gateway=tokens["gateway"],
            internal_token_mcp=tokens["mcp"],
            internal_token_agent=tokens["agent"],
            internal_token_voice=tokens["voice"],
            confirm_token_keys=f"k1:{secrets.token_hex(32)}",
            confirm_token_active_kid="k1",  # noqa: S106 - a key id, not a secret
            embedding_provider="none",
        ),
        embedder=embedder,
    )
    item_ids = {row["slug"]: str(row["id"]) for row in rows.items}
    slug_of = {v: k for k, v in item_ids.items()}
    results: dict[str, list[ConvResult]] = {}
    transport = httpx2.ASGITransport(app=core_app)
    async with (
        core_app.router.lifespan_context(core_app),
        open_checkpointer(dsn) as saver,
        httpx2.AsyncClient(
            transport=transport,
            base_url="http://core",
            headers={"authorization": f"Bearer {tokens['gateway']}"},
        ) as staff,
    ):
        core = CoreClient("http://core", tokens["mcp"], transport=transport)
        try:
            mcp = InProcessMcp(build_server(core))
            for provider, (llm, models) in providers.items():
                agent = Agent(checkpointer=saver, llm=llm, models=models, mcp=mcp)
                results[provider] = []
                for conv in dataset.conversations:
                    outcome = await run_conversation(
                        agent,
                        core,
                        staff,
                        conv,
                        provider=provider,
                        thread_id=f"eval:{run_id}:{provider}:{conv.id}",
                        item_ids=item_ids,
                        slug_of=slug_of,
                    )
                    results[provider].append(outcome)
                    progress(f"{provider} {conv.id}: {'error' if outcome.error else 'done'}")
        finally:
            await core.aclose()
    return results
