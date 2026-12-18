"""Provider adapters: message and tool conversion (offline), plus one opt-in live
round trip per provider (``LIVE=1`` and the provider's key; costs a fraction of a cent).
"""

import os
from typing import Any

import pytest

from orderbol_agent.llm import ModelRole
from orderbol_agent.llm_anthropic import to_messages
from orderbol_agent.llm_openai import to_input, to_tools
from orderbol_agent.main import llm_for, models_for
from orderbol_agent.settings import Settings
from orderbol_ordering.tools import ToolSpec

TOOL_LOOP: list[dict[str, Any]] = [
    {"role": "user", "content": "2 naan"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "c1", "name": "search_menu", "arguments": {"query": "naan"}},
            {"id": "c2", "name": "view_cart", "arguments": {}},
        ],
    },
    {"role": "tool", "tool_call_id": "c1", "name": "search_menu", "content": "{}"},
    {"role": "tool", "tool_call_id": "c2", "name": "view_cart", "content": "{}", "is_error": True},
]


def test_openai_input_items() -> None:
    items = to_input(TOOL_LOOP)
    assert items[0] == {"role": "user", "content": "2 naan"}
    assert [i.get("type") for i in items[1:]] == [
        "function_call",
        "function_call",
        "function_call_output",
        "function_call_output",
    ]
    assert items[1]["arguments"] == '{"query": "naan"}'
    assert items[3] == {"type": "function_call_output", "call_id": "c1", "output": "{}"}


def test_openai_replays_its_own_items_unchanged() -> None:
    raw = [{"type": "reasoning", "encrypted_content": "x"}, {"type": "function_call"}]
    message = {"role": "assistant", "content": "", "opaque": raw, "provider": "openai"}
    assert to_input([message]) == raw
    other = {"role": "assistant", "content": "hi", "opaque": raw, "provider": "anthropic"}
    assert to_input([other]) == [{"role": "assistant", "content": "hi"}]


def test_openai_tools_are_not_strict() -> None:
    spec = ToolSpec("t", "d", {"type": "object", "properties": {}})
    assert to_tools([spec]) == [
        {
            "type": "function",
            "name": "t",
            "description": "d",
            "parameters": spec.parameters,
            "strict": False,
        }
    ]


def test_anthropic_groups_tool_results_into_one_user_message() -> None:
    out = to_messages(TOOL_LOOP)
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert [b["type"] for b in out[1]["content"]] == ["tool_use", "tool_use"]
    results = out[2]["content"]
    assert [b["tool_use_id"] for b in results] == ["c1", "c2"]
    assert results[1]["is_error"] is True
    assert "is_error" not in results[0]


def test_anthropic_merges_same_role_text() -> None:
    out = to_messages(
        [
            {"role": "user", "content": "a"},
            {"role": "user", "content": "b"},
            {"role": "assistant", "content": ""},
            {"role": "assistant", "content": "c"},
        ]
    )
    assert out == [{"role": "user", "content": "a\nb"}, {"role": "assistant", "content": "c"}]


def test_no_key_means_no_client(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    for provider in ("openai", "anthropic"):
        settings = Settings(
            internal_token_agent="a" * 40, agent_llm_provider=provider, openai_api_key=""
        )
        assert llm_for(settings) is None
        roles = models_for(settings)
        assert roles.large.model
        assert roles.small.model


@pytest.mark.skipif(os.environ.get("LIVE") != "1", reason="live provider calls are opt-in (LIVE=1)")
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
async def test_live_tool_round_trip(provider: str) -> None:
    settings = Settings()  # type: ignore[call-arg]
    settings = settings.model_copy(update={"agent_llm_provider": provider})
    client = llm_for(settings)
    if client is None:
        pytest.skip(f"no {provider} key in the environment")
    role: ModelRole = models_for(settings).large
    tool = ToolSpec(
        "get_price",
        "Price of a dish in paise.",
        {"type": "object", "properties": {"dish": {"type": "string"}}, "required": ["dish"]},
    )
    messages: list[dict[str, Any]] = [{"role": "user", "content": "What does garlic naan cost?"}]
    try:
        first = await client.generate(
            role=role, purpose="live", system="Use the tool.", messages=messages, tools=[tool]
        )
        [called] = first.tool_calls
        assert called.name == "get_price"
        messages += [
            {
                "role": "assistant",
                "content": first.text,
                "tool_calls": [
                    {"id": called.id, "name": called.name, "arguments": called.arguments}
                ],
                "opaque": first.opaque,
                "provider": client.provider,
            },
            {"role": "tool", "tool_call_id": called.id, "name": called.name, "content": "7000"},
        ]
        heard: list[str] = []
        second = await client.generate(
            role=role,
            purpose="live",
            system="Use the tool.",
            messages=messages,
            tools=[tool],
            on_text=heard.append,
        )
        assert "70" in second.text
        assert "".join(heard) == second.text
        assert second.usage.input_tokens > 0
    finally:
        await client.aclose()
