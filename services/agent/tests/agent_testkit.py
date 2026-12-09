"""Helpers for agent tests (a uniquely named module on the test pythonpath)."""

from __future__ import annotations

import re
import uuid
from typing import Any

from orderbol_agent.llm import FakeRequest, LLMResponse, ModelRole, Models, call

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
