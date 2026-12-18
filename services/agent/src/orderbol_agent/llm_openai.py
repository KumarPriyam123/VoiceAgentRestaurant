"""OpenAI implementation of the LLM interface (Responses API, streamed).

Doc: https://developers.openai.com/api/docs/guides/function-calling (tools,
``function_call`` / ``function_call_output`` items, streaming events). Responses
are not stored (``store=False``); reasoning items come back encrypted and are
passed back unchanged within one tool loop, as the function-calling guide asks.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from openai import AsyncOpenAI, OpenAIError

from orderbol_agent.llm import (
    LLMError,
    LLMResponse,
    Message,
    ModelRole,
    TextSink,
    ToolCall,
    Usage,
)
from orderbol_ordering.tools import ToolSpec


def to_input(messages: Sequence[Message]) -> list[Any]:
    items: list[Any] = []
    for m in messages:
        role = m["role"]
        if role == "user":
            items.append({"role": "user", "content": m["content"]})
        elif role == "assistant":
            if m.get("provider") == "openai" and m.get("opaque"):
                items.extend(m["opaque"])
                continue
            if m.get("content"):
                items.append({"role": "assistant", "content": m["content"]})
            for c in m.get("tool_calls") or []:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": c["id"],
                        "name": c["name"],
                        "arguments": json.dumps(c["arguments"]),
                    }
                )
        elif role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": m["tool_call_id"],
                    "output": m["content"],
                }
            )
    return items


def to_tools(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    # strict=False: MCP schemas have optional fields, which strict mode does not allow.
    return [
        {
            "type": "function",
            "name": t.name,
            "description": t.description,
            "parameters": t.parameters,
            "strict": False,
        }
        for t in tools
    ]


class OpenAIClient:
    provider = "openai"

    def __init__(self, api_key: str, *, client: AsyncOpenAI | None = None) -> None:
        self._client = client or AsyncOpenAI(api_key=api_key, max_retries=2, timeout=30.0)

    async def generate(
        self,
        *,
        role: ModelRole,
        purpose: str,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        on_text: TextSink | None = None,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": role.model,
            "instructions": system,
            "input": to_input(messages),
            "max_output_tokens": role.max_output_tokens,
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "stream": True,
        }
        if tools:
            kwargs["tools"] = to_tools(tools)
        if role.effort:
            kwargs["reasoning"] = {"effort": role.effort}
        final: Any = None
        try:
            stream = await self._client.responses.create(**kwargs)
            async for event in stream:
                if event.type == "response.output_text.delta":
                    if on_text:
                        on_text(event.delta)
                elif event.type in ("response.completed", "response.incomplete"):
                    final = event.response
                elif event.type == "response.failed":
                    raise LLMError(f"openai response failed: {event.response.error}")
                elif event.type == "error":
                    raise LLMError(f"openai stream error: {event.message}")
        except OpenAIError as err:
            raise LLMError(f"openai: {type(err).__name__}") from err
        if final is None:
            raise LLMError("openai stream ended without a response")
        tool_calls = []
        for item in final.output:
            if item.type == "function_call":
                try:
                    arguments = json.loads(item.arguments or "{}")
                except json.JSONDecodeError:
                    arguments = {"_unparsable": item.arguments}
                tool_calls.append(ToolCall(item.call_id, item.name, arguments))
        usage = Usage()
        if final.usage is not None:
            usage = Usage(final.usage.input_tokens, final.usage.output_tokens)
        return LLMResponse(
            text=final.output_text or "",
            tool_calls=tuple(tool_calls),
            usage=usage,
            opaque=list(final.output),
        )

    async def aclose(self) -> None:
        await self._client.close()
