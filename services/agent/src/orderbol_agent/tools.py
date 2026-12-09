"""The agent's view of the MCP server: tool calls, resources, and the tool lists
each model is allowed to see.

Models never see the arguments code owns (cart id, versions, confirmation token,
idempotency key): those are removed from the schemas they get and filled in by
the graph. ``request_confirmation`` and ``place_order`` are called only by graph
nodes; no model's tool list ever contains them (I3).
"""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import MCPServer

from orderbol_agent.llm import ToolSpec

MENU_URI = "menu://current"
ALLERGEN_POLICY_URI = "policy://allergens"

FINISH_ORDER = "finish_order"
READ_MENU = "read_menu"

# Tools a model may call, by node. Everything else is called by code or not at all.
ORDER_TOOLS = (
    "search_menu",
    "resolve_dish",
    "get_item",
    "add_to_cart",
    "update_cart_line",
    "remove_from_cart",
    "view_cart",
)
QA_TOOLS = ("search_menu", "resolve_dish", "get_item")
CART_TOOLS = frozenset({"add_to_cart", "update_cart_line", "remove_from_cart", "view_cart"})
CODE_ONLY_TOOLS = frozenset(
    {"create_cart", "request_confirmation", "place_order", "order_status", "request_staff"}
)
CODE_OWNED_ARGS = frozenset(
    {"cart_id", "expected_version", "cart_version", "confirmation_token", "idempotency_key"}
)

LOCAL_SPECS = {
    FINISH_ORDER: ToolSpec(
        FINISH_ORDER,
        "The guest has finished choosing. Call this when they say that is all, or ask to "
        "place or confirm the order. The system then reads the order back and asks the "
        "guest to confirm; you cannot place orders.",
        {"type": "object", "properties": {}, "additionalProperties": False},
    ),
    READ_MENU: ToolSpec(
        READ_MENU,
        "The whole current menu as JSON (categories, dishes, prices, options, listed "
        "allergens). Use search_menu for one dish; use this for questions about the menu "
        "as a whole.",
        {"type": "object", "properties": {}, "additionalProperties": False},
    ),
}


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    data: dict[str, Any]

    @property
    def code(self) -> str | None:
        return None if self.ok else str(self.data.get("code") or "TOOL_ERROR")

    def text(self) -> str:
        body = self.data if self.ok else {"error": self.data}
        return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def unavailable(message: str = "The restaurant system did not answer.") -> ToolResult:
    return ToolResult(False, {"code": "TOOL_UNAVAILABLE", "message": message})


def model_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """An MCP input schema without the arguments code fills in."""
    out = copy.deepcopy(dict(schema))
    props = out.get("properties") or {}
    for name in CODE_OWNED_ARGS:
        props.pop(name, None)
    if "required" in out:
        out["required"] = [r for r in out["required"] if r not in CODE_OWNED_ARGS]
    return out


class Tools(Protocol):
    async def call(self, name: str, args: Mapping[str, Any]) -> ToolResult: ...

    async def read(self, uri: str) -> str: ...

    async def specs(self) -> dict[str, ToolSpec]:
        """Model-facing specs of the MCP tools, code-owned arguments removed."""
        ...


@dataclass
class SpecCache:
    specs: dict[str, ToolSpec] | None = None
    resources: dict[str, str] = field(default_factory=dict)


class McpTools:
    def __init__(self, client: Client, cache: SpecCache) -> None:
        self._client = client
        self._cache = cache

    async def call(self, name: str, args: Mapping[str, Any]) -> ToolResult:
        try:
            result = await self._client.call_tool(name, dict(args))
        except Exception:
            return unavailable()
        if result.is_error:
            text = "".join(getattr(c, "text", "") for c in result.content)
            try:
                body = json.loads(text)
                error = body.get("error", body) if isinstance(body, dict) else {}
            except json.JSONDecodeError:
                error = {}
            if not isinstance(error, dict) or "code" not in error:
                error = {"code": "TOOL_ERROR", "message": text[:500]}
            return ToolResult(False, error)
        return ToolResult(True, dict(result.structured_content or {}))

    async def read(self, uri: str) -> str:
        if uri == ALLERGEN_POLICY_URI and uri in self._cache.resources:
            return self._cache.resources[uri]
        result = await self._client.read_resource(uri)
        text = "".join(getattr(c, "text", "") for c in result.contents)
        if uri == ALLERGEN_POLICY_URI:
            self._cache.resources[uri] = text
        return text

    async def specs(self) -> dict[str, ToolSpec]:
        if self._cache.specs is None:
            listed = (await self._client.list_tools()).tools
            self._cache.specs = {
                t.name: ToolSpec(t.name, t.description or "", model_schema(t.input_schema))
                for t in listed
                if t.name not in CODE_ONLY_TOOLS
            }
        return self._cache.specs


class McpConnector(Protocol):
    def session(self) -> Any:
        """An async context manager yielding ``Tools`` for one turn."""
        ...


class HttpMcp:
    """The MCP server over Streamable HTTP, one session per turn.

    A session per turn keeps every MCP stream inside the task that runs the turn
    and survives an MCP restart between turns without reconnect logic.
    """

    def __init__(self, base_url: str, token: str) -> None:
        self._url = base_url.rstrip("/") + "/mcp"
        self._token = token
        self._cache = SpecCache()

    @asynccontextmanager
    async def session(self) -> AsyncIterator[Tools]:
        async with (
            httpx2.AsyncClient(
                headers={"authorization": f"Bearer {self._token}"},
                timeout=httpx2.Timeout(15.0, read=60.0),
            ) as http,
            Client(streamable_http_client(self._url, http_client=http)) as client,
        ):
            yield McpTools(client, self._cache)


class InProcessMcp:
    """An in-process MCP server (tests and evals): same protocol, no network."""

    def __init__(self, server: MCPServer) -> None:
        self._server = server
        self._cache = SpecCache()

    @asynccontextmanager
    async def session(self) -> AsyncIterator[Tools]:
        async with Client(self._server) as client:
            yield McpTools(client, self._cache)
