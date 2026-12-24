"""Agent service entrypoint: ``uvicorn orderbol_agent.main:create_app --factory``.

On Windows add ``--loop asyncio:SelectorEventLoop``: psycopg's async mode (the
checkpointer) does not run on the default Proactor loop.

API:
- ``POST /chat/{thread_id}``: one guest turn, streamed as server-sent events
  (``text`` per finished sentence, then ``done``). Callers: gateway.
- ``POST /internal/turn``: the same turn as one JSON response. Callers: voice, gateway.
- ``POST /internal/summary``: two sentences about a finished call. Callers: voice.
"""

# No ``from __future__ import annotations`` here: FastAPI must resolve the route
# signatures, which refer to names local to create_app.
import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Path, status
from fastapi.responses import Response, StreamingResponse
from langgraph.checkpoint.base import BaseCheckpointSaver
from pydantic import BaseModel, ConfigDict, Field

from orderbol_agent.checkpoint import forget_older_than, open_checkpointer
from orderbol_agent.llm import LLMClient, LLMError, ModelRole, Models
from orderbol_agent.runner import Agent
from orderbol_agent.settings import Settings
from orderbol_ordering.tools import HttpMcp, McpConnector
from pycommon.app import create_base_app
from pycommon.auth import InternalAuth
from pycommon.log import mask_phones
from pycommon.settings import secret_value

SERVICE = "agent"
VERSION = "0.5.0"
THREAD_ID = r"^[A-Za-z0-9._:-]{1,128}$"
SSE_HEADERS = {"cache-control": "no-cache", "x-accel-buffering": "no"}

log = logging.getLogger(__name__)


def models_for(settings: Settings) -> Models:
    if settings.agent_llm_provider == "anthropic":
        return Models(
            large=ModelRole(settings.anthropic_model_large, settings.anthropic_effort_large, 4096),
            small=ModelRole(settings.anthropic_model_small, settings.anthropic_effort_small, 1024),
        )
    return Models(
        large=ModelRole(settings.openai_model_large, settings.openai_effort_large, 4096),
        small=ModelRole(settings.openai_model_small, settings.openai_effort_small, 1024),
    )


def llm_for(settings: Settings) -> LLMClient | None:
    """The configured provider's client, or ``None`` when its key is missing."""
    if settings.agent_llm_provider == "anthropic":
        if not settings.anthropic_api_key:
            return None
        from orderbol_agent.llm_anthropic import AnthropicClient

        return AnthropicClient(secret_value(settings.anthropic_api_key))
    if not settings.openai_api_key:
        return None
    from orderbol_agent.llm_openai import OpenAIClient

    return OpenAIClient(secret_value(settings.openai_api_key))


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatIn(_In):
    text: Annotated[str, Field(min_length=1, max_length=500)]
    channel: Literal["dine_in", "takeaway"] = "takeaway"
    table_number: Annotated[int, Field(ge=1, le=999)] | None = None
    phone_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None


class TurnIn(ChatIn):
    thread_id: Annotated[str, Field(pattern=THREAD_ID)]
    # The number a phone call comes from (P15). Offered for WhatsApp; never kept as such.
    caller_phone: Annotated[str, Field(pattern=r"^91[6-9]\d{9}$")] | None = None


class HeardIn(BaseModel):
    text: Annotated[str, Field(max_length=4000)]


class RetentionIn(BaseModel):
    days: Annotated[int, Field(ge=1, le=365)]


class HeardOut(BaseModel):
    truncated: bool
    readback_voided: bool


class SummaryTurn(_In):
    role: Literal["guest", "assistant", "system"]
    text: Annotated[str, Field(max_length=4000)]


class SummaryIn(_In):
    turns: Annotated[list[SummaryTurn], Field(min_length=1, max_length=400)]


class SummaryOut(BaseModel):
    summary: str
    model: str
    input_tokens: int
    output_tokens: int


MAX_SUMMARY = 500  # characters; core refuses more
CHAT_EVENTS = frozenset({"text", "done"})
VOICE_EVENTS = frozenset({"text", "readback", "placed", "handoff", "contact_saved", "llm", "done"})


class TurnOut(BaseModel):
    reply: str
    sentences: list[str]
    language: str | None
    stage: str
    cart: dict[str, Any] | None
    order: dict[str, Any] | None


def _sse(event: dict[str, Any]) -> bytes:
    kind = event["type"]
    data = {k: v for k, v in event.items() if k != "type"}
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def create_app(
    settings: Settings | None = None,
    *,
    llm: LLMClient | None = None,
    mcp: McpConnector | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> FastAPI:
    settings = settings or Settings()  # values come from the environment
    auth = InternalAuth(
        {"gateway": settings.internal_token_gateway, "voice": settings.internal_token_voice}
    )
    tasks: set[asyncio.Task[None]] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            saver = checkpointer
            if saver is None and settings.database_url:
                saver = await stack.enter_async_context(
                    open_checkpointer(settings.database_url, settings.agent_checkpoint_schema)
                )
            client = llm or llm_for(settings)
            app.state.agent = None
            app.state.memory = saver
            if saver is not None and client is not None:
                app.state.agent = Agent(
                    checkpointer=saver,
                    llm=client,
                    models=models_for(settings),
                    mcp=mcp
                    or HttpMcp(settings.mcp_url, secret_value(settings.internal_token_agent)),
                    history_messages=settings.agent_history_messages,
                )
            else:
                log.warning("agent not ready: needs DATABASE_URL and the provider's API key")
            try:
                yield
            finally:
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                if client is not None and llm is None:
                    await client.aclose()

    app = create_base_app(service=SERVICE, settings=settings, version=VERSION, lifespan=lifespan)

    def agent() -> Agent:
        current: Agent | None = app.state.agent
        if current is None:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "agent not configured (database or LLM key)"
            )
        return current

    def memory() -> BaseCheckpointSaver[Any]:
        """Conversations can be deleted without a model, so this does not need one."""
        saver: BaseCheckpointSaver[Any] | None = app.state.memory
        if saver is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no database configured")
        return saver

    def stream_turn(
        thread_id: str,
        body: ChatIn,
        kinds: frozenset[str],
        caller_phone: str | None = None,
    ) -> StreamingResponse:
        """A turn as server-sent events. The turn runs to the end even if the client
        goes away, so a confirmed order is never left half-placed."""
        runner = agent()
        queue: asyncio.Queue[dict[str, Any] | None] = (
            asyncio.Queue()
        )  # a turn yields a few dozen events at most

        async def produce() -> None:
            try:
                async for event in runner.turn(
                    thread_id,
                    body.text,
                    channel=body.channel,
                    table_number=body.table_number,
                    phone_hash=body.phone_hash,
                    caller_phone=caller_phone,
                ):
                    if event["type"] in kinds:
                        await queue.put(event)
            except Exception:
                log.exception("turn failed", extra={"thread_id": thread_id})
                await queue.put({"type": "error", "message": "turn failed"})
            finally:
                await queue.put(None)

        task = asyncio.create_task(produce())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

        async def stream() -> AsyncIterator[bytes]:
            while (event := await queue.get()) is not None:
                yield _sse(event)

        return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    @app.post("/chat/{thread_id}", tags=["chat"], response_class=StreamingResponse)
    async def chat(
        body: ChatIn,
        thread_id: Annotated[str, Path(pattern=THREAD_ID)],
        _caller: Annotated[str, Depends(auth.require("gateway"))],
    ) -> StreamingResponse:
        """One guest turn as server-sent events: ``text`` per sentence, then ``done``."""
        return stream_turn(thread_id, body, CHAT_EVENTS)

    @app.post("/internal/turn/stream", tags=["chat"], response_class=StreamingResponse)
    async def voice_turn(
        body: TurnIn, _caller: Annotated[str, Depends(auth.require("voice"))]
    ) -> StreamingResponse:
        """A turn for the voice service: sentences as they are ready (for TTS), the
        read-back, order and handoff events (for the cart panel), the tokens each model
        call used (``llm``, for the call's cost), then ``done``."""
        return stream_turn(body.thread_id, body, VOICE_EVENTS, body.caller_phone)

    @app.post("/internal/threads/{thread_id}/heard", tags=["chat"])
    async def heard(
        body: HeardIn,
        thread_id: Annotated[str, Path(pattern=THREAD_ID)],
        _caller: Annotated[str, Depends(auth.require("voice"))],
    ) -> HeardOut:
        """Barge-in: cut the last reply in the thread's memory to what was played."""
        return HeardOut.model_validate(await agent().heard(thread_id, body.text))

    @app.delete("/internal/threads/{thread_id}", tags=["chat"], status_code=204)
    async def forget(
        thread_id: Annotated[str, Path(pattern=THREAD_ID)],
        _caller: Annotated[str, Depends(auth.require("voice"))],
    ) -> Response:
        """Delete a conversation, at the guest's request."""
        await memory().adelete_thread(thread_id)
        return Response(status_code=204)

    @app.post("/internal/retention", tags=["chat"])
    async def retention(
        body: RetentionIn, _caller: Annotated[str, Depends(auth.require("voice"))]
    ) -> dict[str, int]:
        return {"threads_deleted": await forget_older_than(memory(), body.days)}

    @app.post("/internal/summary", tags=["calls"])
    async def summary(
        body: SummaryIn, _caller: Annotated[str, Depends(auth.require("voice"))]
    ) -> SummaryOut:
        runner = agent()
        try:
            made = await runner.summarise([t.model_dump() for t in body.turns])
        except LLMError as err:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "the model failed") from err
        text = mask_phones(" ".join(made.text.split()))
        if not text:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "the model wrote nothing")
        return SummaryOut(
            summary=text[:MAX_SUMMARY],
            model=runner.models.small.model,
            input_tokens=made.usage.input_tokens,
            output_tokens=made.usage.output_tokens,
        )

    @app.post("/internal/turn", tags=["chat"])
    async def turn(
        body: TurnIn, _caller: Annotated[str, Depends(auth.require("voice", "gateway"))]
    ) -> TurnOut:
        result = await agent().run(
            body.thread_id,
            body.text,
            channel=body.channel,
            table_number=body.table_number,
            phone_hash=body.phone_hash,
        )
        sentences = [e["text"] for e in result["events"] if e["type"] == "text"]
        return TurnOut(
            reply=result["reply"],
            sentences=sentences,
            language=result["language"],
            stage=result["stage"],
            cart=result["cart"],
            order=result["order"],
        )

    return app
