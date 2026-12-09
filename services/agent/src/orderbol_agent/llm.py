"""Provider-neutral LLM interface used by the conversation graph.

Messages are plain dicts so they can be checkpointed:

- ``{"role": "user", "content": str}``
- ``{"role": "assistant", "content": str, "tool_calls": [...], "opaque": ..., "provider": str}``
- ``{"role": "tool", "tool_call_id": str, "name": str, "content": str, "is_error": bool}``

``opaque`` carries the provider's own output items (reasoning or thinking blocks)
inside one tool loop, where providers require them back unchanged. It is never
checkpointed: between turns only user and assistant text is kept.
"""

from __future__ import annotations

import itertools
from collections import defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

Message = dict[str, Any]
TextSink = Callable[[str], None]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class LLMResponse:
    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = field(default_factory=Usage)
    opaque: Any = None


@dataclass(frozen=True)
class ModelRole:
    """One model as the graph uses it: which model, how hard it thinks, output cap."""

    model: str
    effort: str | None
    max_output_tokens: int


@dataclass(frozen=True)
class Models:
    large: ModelRole
    small: ModelRole


class LLMError(Exception):
    """The provider failed (network, refusal, malformed output). The graph hands off."""


class LLMClient(Protocol):
    provider: str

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
        """One model call. ``purpose`` names the graph node (for usage and fakes)."""
        ...

    async def aclose(self) -> None: ...


# ---------- fake for tests and offline plumbing checks ----------


@dataclass(frozen=True)
class FakeRequest:
    purpose: str
    model: str
    system: str
    messages: list[Message]
    tools: list[str]


FakeReply = LLMResponse | Callable[[FakeRequest], LLMResponse]

_ids = itertools.count(1)


def say(text: str) -> LLMResponse:
    return LLMResponse(text=text, usage=Usage(10, len(text.split())))


def call(name: str, **arguments: Any) -> LLMResponse:
    """A response that calls one tool."""
    return calls((name, arguments))


def calls(*items: tuple[str, dict[str, Any]], text: str = "") -> LLMResponse:
    tool_calls = tuple(ToolCall(f"call_{next(_ids)}", name, dict(args)) for name, args in items)
    return LLMResponse(text=text, tool_calls=tool_calls, usage=Usage(10, 5))


class FakeLLM:
    """Scripted replies, queued per purpose (``router``, ``order``, ``qa``, ``gate``).

    A queued reply is a response or a function of the request. When a purpose's
    queue is empty its default is used; with no default the call fails loudly, so
    a test sees every model call it did not expect. Text is streamed word by word.
    """

    provider = "fake"

    def __init__(self, defaults: Mapping[str, FakeReply] | None = None) -> None:
        self._queues: dict[str, deque[FakeReply]] = defaultdict(deque)
        self._defaults = dict(defaults or {})
        self.requests: list[FakeRequest] = []

    def add(self, purpose: str, *replies: FakeReply) -> FakeLLM:
        self._queues[purpose].extend(replies)
        return self

    def pending(self) -> dict[str, int]:
        return {k: len(v) for k, v in self._queues.items() if v}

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
        request = FakeRequest(
            purpose, role.model, system, [dict(m) for m in messages], [t.name for t in tools]
        )
        self.requests.append(request)
        queue = self._queues[purpose]
        if queue:
            reply = queue.popleft()
        elif purpose in self._defaults:
            reply = self._defaults[purpose]
        else:
            raise AssertionError(f"FakeLLM: no scripted reply for {purpose!r}")
        response = reply(request) if callable(reply) else reply
        if on_text and response.text:
            words = response.text.split(" ")
            for i, word in enumerate(words):
                on_text(word if i == len(words) - 1 else word + " ")
        return response

    async def aclose(self) -> None:
        return None
