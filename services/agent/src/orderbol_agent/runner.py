"""Runs one guest turn through the compiled graph and yields its events.

Events (dicts with a ``type``): ``text`` (a finished, guarded sentence),
``tool``, ``llm`` (token usage), ``readback``, ``placed``, ``handoff``, and last
``done`` with the turn's reply, stage, cart and order.
"""

from __future__ import annotations

import asyncio
import json
import weakref
from collections.abc import AsyncIterator
from typing import Any, Literal, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

from orderbol_agent import prompts
from orderbol_agent.graph import HEARD, ChatState, TurnContext, build_graph, generate
from orderbol_agent.llm import LLMClient, LLMResponse, Models
from orderbol_ordering.cart import cart_view
from orderbol_ordering.tools import McpConnector

Channel = Literal["dine_in", "takeaway"]


class Agent:
    def __init__(
        self,
        *,
        checkpointer: BaseCheckpointSaver[Any],
        llm: LLMClient,
        models: Models,
        mcp: McpConnector,
        history_messages: int = 16,
    ) -> None:
        self.graph: CompiledStateGraph[Any, Any, Any, Any] = build_graph().compile(
            checkpointer=checkpointer
        )
        self.llm = llm
        self.models = models
        self.mcp = mcp
        self.history_messages = history_messages
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    def _lock(self, thread_id: str) -> asyncio.Lock:
        lock = self._locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[thread_id] = lock
        return lock

    async def state(self, thread_id: str) -> ChatState:
        snapshot = await self.graph.aget_state({"configurable": {"thread_id": thread_id}})
        return cast(ChatState, snapshot.values)

    async def turn(
        self,
        thread_id: str,
        text: str,
        *,
        channel: Channel = "takeaway",
        table_number: int | None = None,
        phone_hash: str | None = None,
        caller_phone: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """One guest turn. Turns of one thread run one at a time (in this process)."""
        lock = self._lock(thread_id)
        async with lock, self.mcp.session() as tools:
            config: Any = {"configurable": {"thread_id": thread_id}}
            context = TurnContext(
                thread_id,
                tools,
                self.llm,
                self.models,
                self.history_messages,
                caller_phone,
            )
            payload = {
                "pending": text,
                "turn": {
                    "channel": channel,
                    "table_number": table_number,
                    "phone_hash": phone_hash,
                },
            }
            async for part in self.graph.astream(
                payload, config, context=context, stream_mode="custom", version="v2"
            ):
                yield cast(dict[str, Any], part["data"])
            state = await self.state(thread_id)
        yield {
            "type": "done",
            "reply": " ".join(state.get("reply") or []),
            "language": state.get("language"),
            "stage": state.get("stage") or "ordering",
            "cart": cart_view(state.get("cart")),
            "order": state.get("order"),
        }

    async def heard(self, thread_id: str, text: str) -> dict[str, Any]:
        """The guest interrupted the last reply after hearing only ``text``.

        Waits for the thread's turn to finish, then cuts the last assistant message
        to the heard text. A read-back the guest did not hear to the end is marked
        unheard: a "yes" to it gets the read-back again instead of an order (I3). The
        same goes for the question whether we may write to the guest on WhatsApp (I7).
        """
        async with self._lock(thread_id):
            state = await self.state(thread_id)
            last = next(
                (m for m in reversed(state.get("messages") or []) if m.get("role") == "assistant"),
                None,
            )
            heard = text.strip()
            if last is None or heard == (last.get("content") or "").strip():
                return {"truncated": False, "readback_voided": False}
            update: dict[str, Any] = {"messages": [{"op": HEARD, "content": heard}]}
            if state.get("phone_stage") in ("confirming", "offered"):
                update["phone_heard"] = False
            readback = state.get("readback")
            voided = False
            if state.get("stage") == "confirming" and readback is not None:
                update["readback"] = {**readback, "heard": False}
                voided = True
            config: Any = {"configurable": {"thread_id": thread_id}}
            await self.graph.aupdate_state(config, update, as_node="respond")
        return {"truncated": True, "readback_voided": voided}

    async def summarise(self, turns: list[dict[str, str]]) -> LLMResponse:
        """What happened in a finished call, for the owner's call log."""
        transcript = json.dumps(turns, ensure_ascii=False)
        return await generate(
            self.llm,
            role=self.models.small,
            purpose="summary",
            system=prompts.SUMMARY,
            messages=[{"role": "user", "content": transcript}],
        )

    async def run(self, thread_id: str, text: str, **kwargs: Any) -> dict[str, Any]:
        """A whole turn: the ``done`` event plus every other event in ``events``."""
        events = [e async for e in self.turn(thread_id, text, **kwargs)]
        done = events[-1]
        return {**done, "events": events[:-1]}
