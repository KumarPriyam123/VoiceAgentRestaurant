"""Core unreachable, and the stdio entry point a desktop host launches."""

import json
import os
import secrets
import sys

import pytest
from mcp import Client, MCPError, StdioServerParameters

from orderbol_mcp.core_client import UNAVAILABLE, CoreClient
from orderbol_mcp.server import ALLERGEN_POLICY_URI, build_server

CLOSED_PORT = "http://127.0.0.1:1"


async def test_core_down_is_a_tool_error_with_a_handoff_hint() -> None:
    srv = build_server(CoreClient(CLOSED_PORT, "x" * 32, timeout=2.0))
    async with Client(srv, raise_exceptions=True) as client:
        result = await client.call_tool(
            "view_cart", {"cart_id": "00000000-0000-4000-8000-000000000000"}
        )
    assert result.is_error
    error = json.loads(result.content[0].text)["error"]  # type: ignore[union-attr]
    assert error["code"] == UNAVAILABLE
    assert "staff" in error["next_step"]


async def test_core_down_fails_a_resource_read() -> None:
    srv = build_server(CoreClient(CLOSED_PORT, "x" * 32, timeout=2.0))
    async with Client(srv, raise_exceptions=True) as client:
        with pytest.raises(MCPError):
            await client.read_resource(ALLERGEN_POLICY_URI)


async def test_stdio_entry_point_speaks_mcp_on_stdout() -> None:
    env = {
        **{k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP")},
        "INTERNAL_TOKEN_MCP": secrets.token_hex(24),
        "CORE_URL": CLOSED_PORT,  # the tool call below logs a warning: it must go to stderr
        "PYTHONIOENCODING": "utf-8",
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "orderbol_mcp.stdio"], env=env
    )
    async with Client(params) as client:
        tools = [t.name for t in (await client.list_tools()).tools]
        assert "request_confirmation" in tools
        result = await client.call_tool(
            "view_cart", {"cart_id": "00000000-0000-4000-8000-000000000000"}
        )
        assert result.is_error
        assert json.loads(result.content[0].text)["error"]["code"] == UNAVAILABLE  # type: ignore[union-attr]
