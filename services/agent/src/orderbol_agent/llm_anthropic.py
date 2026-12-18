"""Anthropic implementation of the LLM interface (Messages API, streamed).

Docs: https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls
(``tool_result`` blocks first in the next user message),
https://platform.claude.com/docs/en/build-with-claude/streaming (``messages.stream``),
https://platform.claude.com/docs/en/build-with-claude/effort (``output_config.effort``).
Thinking blocks are passed back unchanged within one tool loop.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from anthropic import AnthropicError, AsyncAnthropic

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


def _block(block: Any) -> dict[str, Any] | None:
    """A response content block as request input (only the fields the API takes back)."""
    kind = block.type
    if kind == "text":
        return {"type": "text", "text": block.text}
    if kind == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    if kind == "thinking":
        return {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
    if kind == "redacted_thinking":
        return {"type": "redacted_thinking", "data": block.data}
    return None


def _is_tool_results(message: dict[str, Any]) -> bool:
    content = message["content"]
    return (
        message["role"] == "user"
        and isinstance(content, list)
        and all(b.get("type") == "tool_result" for b in content)
    )


def to_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "tool":
            block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": m["tool_call_id"],
                "content": m["content"],
            }
            if m.get("is_error"):
                block["is_error"] = True
            if out and _is_tool_results(out[-1]):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue
        content: Any
        if role == "assistant" and m.get("provider") == "anthropic" and m.get("opaque"):
            content = list(m["opaque"])
        elif role == "assistant" and m.get("tool_calls"):
            content = [{"type": "text", "text": m["content"]}] if m.get("content") else []
            content += [
                {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]}
                for c in m["tool_calls"]
            ]
        else:
            content = m["content"]
            if not content:
                continue
        # Roles must alternate: merge plain text into the previous message of the same role.
        if out and out[-1]["role"] == role and isinstance(content, str):
            prev = out[-1]["content"]
            if isinstance(prev, str):
                out[-1]["content"] = f"{prev}\n{content}"
                continue
        out.append({"role": role, "content": content})
    return out


class AnthropicClient:
    provider = "anthropic"

    def __init__(self, api_key: str, *, client: AsyncAnthropic | None = None) -> None:
        self._client = client or AsyncAnthropic(api_key=api_key, max_retries=2, timeout=30.0)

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
            "max_tokens": role.max_output_tokens,
            "system": system,
            "messages": to_messages(messages),
        }
        if tools:
            kwargs["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
        if role.effort:
            kwargs["output_config"] = {"effort": role.effort}
        try:
            async with self._client.messages.stream(**kwargs) as stream:
                async for text in stream.text_stream:
                    if on_text:
                        on_text(text)
                final = await stream.get_final_message()
        except AnthropicError as err:
            raise LLMError(f"anthropic: {type(err).__name__}") from err
        text = "".join(b.text for b in final.content if b.type == "text")
        tool_calls = tuple(
            ToolCall(b.id, b.name, dict(b.input)) for b in final.content if b.type == "tool_use"
        )
        opaque = [b for b in (_block(x) for x in final.content) if b is not None]
        usage = Usage(
            final.usage.input_tokens
            + (final.usage.cache_read_input_tokens or 0)
            + (final.usage.cache_creation_input_tokens or 0),
            final.usage.output_tokens,
        )
        return LLMResponse(text=text, tool_calls=tool_calls, usage=usage, opaque=opaque)

    async def aclose(self) -> None:
        await self._client.close()
