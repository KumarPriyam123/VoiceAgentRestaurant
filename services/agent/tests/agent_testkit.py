"""Helpers for agent tests (a uniquely named module on the test pythonpath)."""

from __future__ import annotations

import contextlib
import re
import secrets
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx2

from orderbol_agent.checkpoint import open_checkpointer
from orderbol_agent.llm import FakeRequest, LLMClient, LLMResponse, ModelRole, Models, call
from orderbol_agent.runner import Agent
from orderbol_core.main import create_app as create_core_app
from orderbol_core.settings import Settings as CoreSettings
from orderbol_mcp.core_client import CoreClient
from orderbol_mcp.server import build_server
from orderbol_ordering.tools import InProcessMcp

CHECKPOINT_SCHEMA = "langgraph"
MODELS = Models(large=ModelRole("fake-large", None, 1000), small=ModelRole("fake-small", None, 100))


def thread() -> str:
    return f"test:{uuid.uuid4()}"


def line_id(request: FakeRequest, name_en: str) -> str:
    """A cart line id from the cart the order agent's system prompt shows."""
    match = re.search(r"line_id (\S+): \d+ x " + re.escape(name_en), request.system)
    assert match, f"{name_en} not in the cart shown to the model:\n{request.system}"
    return match.group(1)


def update_line(name_en: str, qty: int) -> Any:
    def reply(request: FakeRequest) -> LLMResponse:
        return call("update_cart_line", line_id=line_id(request, name_en), qty=qty)

    return reply


def kinds(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [e for e in events if e["type"] == kind]


def tool_calls(events: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [e for e in events if e["type"] == "tool" and e["name"] == name]


@contextlib.asynccontextmanager
async def stack(dsn: str, llm: LLMClient) -> AsyncIterator[Agent]:
    """A whole agent in this process: core app, MCP server, checkpointer, ``llm``.

    Used where a fixture cannot be (a child process; a test that kills one).
    """
    tokens = {name: secrets.token_hex(24) for name in ("gateway", "mcp", "agent", "voice")}
    core_app = create_core_app(
        CoreSettings(
            database_url=dsn,
            internal_token_gateway=tokens["gateway"],
            internal_token_mcp=tokens["mcp"],
            internal_token_agent=tokens["agent"],
            internal_token_voice=tokens["voice"],
            confirm_token_keys=f"k1:{secrets.token_hex(32)}",
            confirm_token_active_kid="k1",
            embedding_provider="none",
        ),
        embedder=None,
    )
    core = CoreClient("http://core", tokens["mcp"], transport=httpx2.ASGITransport(app=core_app))
    try:
        async with open_checkpointer(dsn, CHECKPOINT_SCHEMA, max_size=2) as saver:
            yield Agent(
                checkpointer=saver, llm=llm, models=MODELS, mcp=InProcessMcp(build_server(core))
            )
    finally:
        await core.aclose()
        await core_app.state.engine.dispose()
