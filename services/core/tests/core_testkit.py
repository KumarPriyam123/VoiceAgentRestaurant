"""Helpers shared by core's tests (imported by name; see pytest ``pythonpath``)."""

import secrets
from pathlib import Path
from typing import Any

import httpx2
from alembic.config import Config
from sqlalchemy import Executable, Row, select, text, update

from orderbol_core.db import create_engine
from orderbol_core.schema import RUNTIME_TABLES, SCHEMA, events_outbox, menu_items
from orderbol_core.seed import SeedRows, apply_seed

CORE_DIR = Path(__file__).resolve().parents[1]


def alembic_config(dsn: str) -> Config:
    cfg = Config(str(CORE_DIR / "alembic.ini"))
    cfg.attributes["dsn"] = dsn
    cfg.attributes["configure_logger"] = False
    return cfg


async def drop_schema(dsn: str) -> None:
    engine = create_engine(dsn)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
    finally:
        await engine.dispose()


async def reset_runtime_data(dsn: str, rows: SeedRows) -> None:
    engine = create_engine(dsn)
    try:
        async with engine.begin() as conn:
            names = ", ".join(f"{SCHEMA}.{name}" for name in RUNTIME_TABLES)
            await conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
            await conn.execute(
                update(menu_items).values(
                    available=True, embedding=None, embedding_model=None, embedding_doc_hash=None
                )
            )
            await apply_seed(conn, rows)
    finally:
        await engine.dispose()


class FakeClock:
    """Injectable clock for token expiry tests (Unix seconds)."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Api:
    """Thin helper over the HTTP API; every call goes through routing and auth."""

    def __init__(self, client: httpx2.AsyncClient, tokens: dict[str, str]) -> None:
        self.client = client
        self.tokens = tokens
        self._menu: dict[str, Any] | None = None

    def headers(self, caller: str = "mcp") -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[caller]}"}

    async def get(self, path: str, caller: str = "mcp") -> httpx2.Response:
        return await self.client.get(path, headers=self.headers(caller))

    async def post(self, path: str, body: Any, caller: str = "mcp") -> httpx2.Response:
        return await self.client.post(path, json=body, headers=self.headers(caller))

    async def patch(self, path: str, body: Any, caller: str = "mcp") -> httpx2.Response:
        return await self.client.patch(path, json=body, headers=self.headers(caller))

    async def put(self, path: str, body: Any, caller: str = "mcp") -> httpx2.Response:
        return await self.client.put(path, json=body, headers=self.headers(caller))

    async def delete(self, path: str, caller: str = "mcp") -> httpx2.Response:
        return await self.client.delete(path, headers=self.headers(caller))

    async def item(self, slug: str) -> dict[str, Any]:
        if self._menu is None:
            resp = await self.get("/menu")
            assert resp.status_code == 200, resp.text
            self._menu = {
                item["slug"]: item for c in resp.json()["categories"] for item in c["items"]
            }
        return self._menu[slug]

    async def option_ids(self, slug: str, choices: dict[str, str]) -> list[str]:
        """Option ids for ``{"size": "half", "spice": "hot"}`` style choices."""
        item = await self.item(slug)
        ids = []
        for group in item["option_groups"]:
            if group["key"] in choices:
                wanted = choices[group["key"]]
                ids.append(next(o["id"] for o in group["options"] if o["slug"] == wanted))
        assert len(ids) == len(choices), f"unknown choice in {choices}"
        return ids

    async def new_cart(self, channel: str = "takeaway", table: int | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"channel": channel}
        if table is not None:
            body["table_number"] = table
        resp = await self.post("/carts", body)
        assert resp.status_code == 201, resp.text
        cart: dict[str, Any] = resp.json()
        return cart

    async def add(
        self,
        cart_id: str,
        slug: str,
        qty: int = 1,
        choices: dict[str, str] | None = None,
        **extra: Any,
    ) -> httpx2.Response:
        item = await self.item(slug)
        body = {
            "item_id": item["id"],
            "qty": qty,
            "option_ids": await self.option_ids(slug, choices or {}),
            **extra,
        }
        return await self.post(f"/carts/{cart_id}/lines", body)

    async def confirm(self, cart_id: str) -> httpx2.Response:
        return await self.post(f"/carts/{cart_id}/confirmation", {})

    async def place(
        self, cart_id: str, version: int, token: str, key: str | None = None
    ) -> httpx2.Response:
        body = {
            "cart_id": cart_id,
            "cart_version": version,
            "confirmation_token": token,
            "idempotency_key": key or secrets.token_hex(12),
        }
        return await self.post("/orders", body)

    async def outbox(self, dsn: str) -> list[dict[str, Any]]:
        return await fetch_outbox(dsn)


async def fetch_outbox(dsn: str) -> list[dict[str, Any]]:
    engine = create_engine(dsn)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                select(
                    events_outbox.c.aggregate_type,
                    events_outbox.c.aggregate_id,
                    events_outbox.c.event_type,
                    events_outbox.c.payload,
                ).order_by(events_outbox.c.id)
            )
            return [dict(r._mapping) for r in rows]
    finally:
        await engine.dispose()


async def fetch_all(dsn: str, statement: Executable) -> list[Row[Any]]:
    engine = create_engine(dsn)
    try:
        async with engine.connect() as conn:
            return list((await conn.execute(statement)).all())
    finally:
        await engine.dispose()


async def execute(dsn: str, statement: Executable) -> None:
    engine = create_engine(dsn)
    try:
        async with engine.begin() as conn:
            await conn.execute(statement)
    finally:
        await engine.dispose()
