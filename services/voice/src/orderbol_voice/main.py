"""Voice service entrypoint: ``uvicorn orderbol_voice.main:create_app --factory``."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from starlette.responses import Response

from orderbol_ordering.tools import HttpMcp, McpConnector
from orderbol_voice.base import BaseCall, CallLimits
from orderbol_voice.clients import AgentClient, CallsClient, HttpAgent, HttpCalls, ServiceError
from orderbol_voice.endpoint import EndpointConfig
from orderbol_voice.engines import (
    ElevenLabsStt,
    EngineError,
    LocalStt,
    SarvamStt,
    SarvamTts,
    Stt,
    Tts,
)
from orderbol_voice.jobs import LocalJobs, SqsJobs
from orderbol_voice.lag import LagMonitor
from orderbol_voice.phone import PhoneLineError, PhoneSocket, authorised, open_line
from orderbol_voice.realtime import RealtimeCall, RealtimeDeps
from orderbol_voice.realtime_client import RealtimeClient
from orderbol_voice.realtime_prompt import RealtimeConfig
from orderbol_voice.retention import CallGoingOnError, build_store, forget_call, run_retention
from orderbol_voice.session import CallSession, SessionDeps
from orderbol_voice.settings import Settings
from orderbol_voice.summary import summarise
from orderbol_voice.vad import EnergyVad, SileroVad, Vad, silero_is_valid, silero_path
from pycommon.app import create_base_app
from pycommon.auth import InternalAuth
from pycommon.settings import secret_value

SERVICE = "voice"
log = logging.getLogger("orderbol.voice")

SCRIPT_ID = r"^[A-Za-z0-9-]{1,40}$"  # a call made from a written test script (evals/voice)

# Close codes (RFC 6455 and the IANA registry)
UNSUPPORTED_DATA = 1003
POLICY_VIOLATION = 1008
TRY_AGAIN_LATER = 1013
NO_PASS = 4403  # ours (4000-4999 are free to use): the demo pass is missing or used

DEMO_CALL_S = 180
PHONE_IDLE_S = 30.0  # a line somebody forgot to hang up costs by the minute
PHONE_START_S = 10.0  # for the provider to say what it sends


def build_stt(settings: Settings, keyterms: list[str]) -> tuple[Stt | None, str]:
    if settings.voice_stt == "elevenlabs":
        if settings.elevenlabs_api_key is None:
            return None, "ELEVENLABS_API_KEY is not set"
        if not settings.elevenlabs_training_opt_out:
            return None, "guest audio goes to ElevenLabs only with ELEVENLABS_TRAINING_OPT_OUT=true"
        return ElevenLabsStt(secret_value(settings.elevenlabs_api_key), keyterms), ""
    if settings.voice_stt == "local":
        try:
            return LocalStt(Path(settings.voice_model_dir) / LocalStt.name), ""
        except EngineError as exc:
            return None, str(exc)
    if settings.sarvam_api_key is None:
        return None, "SARVAM_API_KEY is not set"
    return SarvamStt(secret_value(settings.sarvam_api_key)), ""


def build_tts(settings: Settings) -> tuple[Tts | None, str]:
    if settings.sarvam_api_key is None:
        return None, "SARVAM_API_KEY is not set"
    return SarvamTts(secret_value(settings.sarvam_api_key), settings.voice_tts_speaker), ""


def build_vad(settings: Settings) -> Callable[[], Vad]:
    path = silero_path(Path(settings.voice_model_dir))
    if path.is_file() and silero_is_valid(path.read_bytes()):
        session = SileroVad.load_session(path)
        log.info("VAD: Silero", extra={"path": str(path)})
        return lambda: SileroVad(session)
    log.warning("VAD: Silero model missing (scripts/voice.sh models); using the energy fallback")
    return EnergyVad


def create_app(
    settings: Settings | None = None,
    *,
    stt: Stt | None = None,
    tts: Tts | None = None,
    agent: AgentClient | None = None,
    calls: CallsClient | None = None,
    vad: Callable[[], Vad] | None = None,
    realtime: RealtimeClient | None = None,
    mcp: McpConnector | None = None,
) -> FastAPI:
    settings = settings or Settings()  # values come from the environment
    token = secret_value(settings.internal_token_voice)
    store = build_store(settings)
    lag = LagMonitor()
    open_calls: set[BaseCall] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            core = calls or HttpCalls(settings.core_url, token)
            brain = agent or HttpAgent(settings.agent_url, token)
            stack.push_async_callback(core.aclose)
            stack.push_async_callback(brain.aclose)
            dishes: list[str] = []
            try:
                dishes = await core.dish_names()
            except ServiceError:
                log.warning("menu unavailable: speech recognition runs without dish names")
            problems: list[str] = []
            speech_in, speech_out, model = stt, tts, realtime
            if speech_in is None:
                # a local model takes seconds to load
                speech_in, problem = await asyncio.to_thread(build_stt, settings, dishes)
                problems += [problem] if problem else []
            if speech_out is None:
                speech_out, problem = build_tts(settings)
                problems += [problem] if problem else []
            if model is None and settings.openai_api_key is not None:
                model = RealtimeClient(secret_value(settings.openai_api_key))
            for engine in (speech_in, speech_out, model):
                if engine is not None:
                    stack.push_async_callback(engine.aclose)
            limits = CallLimits(
                max_call_s=min(
                    settings.call_max_seconds,
                    DEMO_CALL_S if settings.demo_mode else settings.call_max_seconds,
                ),
                idle_s=settings.call_idle_seconds,
                retention_days=settings.retention_days,
            )
            app.state.core_calls, app.state.agent_client = core, brain
            after_call = partial(summarise, core, brain)
            if settings.post_call_queue_url is None:
                app.state.jobs = LocalJobs(after_call)
            else:
                from orderbol_voice.aws import client

                app.state.jobs = SqsJobs(after_call, client("sqs"), settings.post_call_queue_url)
            stack.push_async_callback(app.state.jobs.aclose)
            app.state.deps = app.state.realtime_deps = None
            if speech_out is not None and model is not None:
                app.state.realtime_deps = RealtimeDeps(
                    client=model,
                    tts=speech_out,
                    calls=core,
                    mcp=mcp or HttpMcp(settings.mcp_url, token),
                    config=RealtimeConfig(
                        model=settings.realtime_model,
                        voice=settings.realtime_voice,
                        effort=settings.realtime_effort,
                        transcribe_model=settings.realtime_transcribe_model,
                        vad_threshold=settings.vad_threshold,
                        silence_ms=settings.vad_silence_ms,
                    ),
                    dishes=tuple(dishes),
                    limits=limits,
                )
            if speech_in is not None and speech_out is not None:
                app.state.deps = SessionDeps(
                    stt=speech_in,
                    tts=speech_out,
                    agent=brain,
                    calls=core,
                    vad=vad or build_vad(settings),
                    recordings=store,
                    endpoint=EndpointConfig(
                        threshold=settings.vad_threshold,
                        min_speech_ms=settings.vad_min_speech_ms,
                        silence_ms=settings.vad_silence_ms,
                    ),
                    limits=limits,
                )
            else:
                log.warning("voice not ready", extra={"problems": problems})
            lag.start()
            stack.push_async_callback(lag.stop)
            yield

    app = create_base_app(service=SERVICE, settings=settings, lifespan=lifespan)
    app.state.lag = lag
    app.state.open_calls = open_calls

    def allow(request: Request, *callers: str) -> None:
        """Only these services may call the route. Without a token configured, none may."""
        tokens = {
            "gateway": settings.internal_token_gateway,
            "n8n": settings.internal_token_n8n,
        }
        known = {name: token for name in callers if (token := tokens[name]) is not None}
        if not known:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no internal token configured")
        if InternalAuth(known).identify(request.headers.get("authorization")) not in known:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "missing or invalid internal token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    async def admit(ws: WebSocket, *, ready: bool, demo_pass: str | None) -> bool:
        if ws.headers.get("origin") not in settings.origins:
            await ws.close(POLICY_VIOLATION)
            return False
        if not ready or len(open_calls) >= settings.voice_max_sessions:
            # Accept first: a browser sees the close code (a refused handshake is opaque).
            await ws.accept()
            await ws.close(TRY_AGAIN_LATER, "busy" if ready else "not configured")
            return False
        if settings.demo_mode:
            # Last, so that a pass is used only for a call that can start.
            refusal = await use_pass(demo_pass)
            if refusal is not None:
                await ws.accept()
                await ws.close(refusal)
                return False
        return True

    async def use_pass(token: str | None) -> int | None:
        if token is None:
            return NO_PASS
        try:
            await app.state.core_calls.redeem_pass(token)
        except ServiceError as err:
            if err.status is not None and err.status < 500:
                return NO_PASS
            log.exception("could not check a demo pass")
            return TRY_AGAIN_LATER
        return None

    async def run(session: BaseCall) -> None:
        open_calls.add(session)
        try:
            await session.run()
        finally:
            open_calls.discard(session)
        if session.consented:
            await app.state.jobs.put(session.call_id)

    @app.websocket("/ws/call")
    async def call(
        ws: WebSocket,
        table: Annotated[int | None, Query(ge=1, le=999)] = None,
        script: Annotated[str | None, Query(pattern=SCRIPT_ID)] = None,
        demo_pass: Annotated[str | None, Query(alias="pass", max_length=100)] = None,
    ) -> None:
        """One guest call, pipeline A. See docs/voice-protocol.md."""
        deps: SessionDeps | None = app.state.deps
        if await admit(ws, ready=deps is not None, demo_pass=demo_pass) and deps is not None:
            channel = "dine_in" if table is not None else "takeaway"
            await run(CallSession(ws, deps, channel=channel, table_number=table, script_id=script))

    @app.websocket("/ws/phone")
    async def phone_call(ws: WebSocket) -> None:
        """One guest call by phone, pipeline A (P15). See docs/phone.md."""
        key = secret_value(settings.phone_stream_key) if settings.phone_stream_key else ""
        token = secret_value(settings.phone_stream_token) if settings.phone_stream_token else ""
        if not (key and token and authorised(ws.headers.get("authorization"), key, token)):
            await ws.close(POLICY_VIOLATION)
            return
        await ws.accept()
        try:
            line = await asyncio.wait_for(open_line(ws), PHONE_START_S)
        except WebSocketDisconnect:
            return
        except (PhoneLineError, TimeoutError) as err:
            log.error("phone line not understood", extra={"problem": str(err) or "no audio"})
            await ws.close(UNSUPPORTED_DATA)
            return
        deps: SessionDeps | None = app.state.deps
        if deps is None or len(open_calls) >= settings.voice_max_sessions:
            log.warning("phone call refused", extra={"problem": "busy" if deps else "not ready"})
            await ws.close(TRY_AGAIN_LATER)
            return
        if settings.demo_mode and not await pay_for_phone_call():
            await ws.close(TRY_AGAIN_LATER)
            return
        limits = replace(deps.limits, idle_s=min(deps.limits.idle_s, PHONE_IDLE_S))
        await run(
            CallSession(
                PhoneSocket(ws, line),
                replace(deps, limits=limits),
                channel="takeaway",
                table_number=None,
                line="phone",
                caller_phone=line.caller,
            )
        )

    async def pay_for_phone_call() -> bool:
        """In the public demo anyone can dial: the same budget holds as for the page."""
        code = settings.phone_invite_code
        if code is None:
            log.error("phone call refused: DEMO_MODE needs PHONE_INVITE_CODE")
            return False
        try:
            token = await app.state.core_calls.issue_pass(secret_value(code))
        except ServiceError as err:
            log.warning("phone call refused: no demo pass", extra={"status": err.status})
            return False
        return await use_pass(token) is None

    @app.websocket("/ws/realtime")
    async def realtime_call(
        ws: WebSocket,
        table: Annotated[int | None, Query(ge=1, le=999)] = None,
        script: Annotated[str | None, Query(pattern=SCRIPT_ID)] = None,
        demo_pass: Annotated[str | None, Query(alias="pass", max_length=100)] = None,
    ) -> None:
        """One guest call, pipeline B. See docs/voice-protocol.md."""
        deps: RealtimeDeps | None = app.state.realtime_deps
        if await admit(ws, ready=deps is not None, demo_pass=demo_pass) and deps is not None:
            channel = "dine_in" if table is not None else "takeaway"
            await run(RealtimeCall(ws, deps, channel=channel, table_number=table, script_id=script))

    @app.get("/internal/recordings/{call_id}/{track}")
    async def recording(
        call_id: UUID,
        track: Literal["guest", "assistant"],
        request: Request,
    ) -> Response:
        """Serve a consented call track strictly to the gateway (P10, I7)."""
        allow(request, "gateway")
        found = await store.serve(str(call_id), track, request.headers.get("range"))
        if found is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="recording not found")
        return found

    @app.post("/internal/retention")
    async def trigger_retention(request: Request) -> dict[str, int]:
        """Delete what is older than RETENTION_DAYS (I7). n8n calls this every night."""
        allow(request, "gateway", "n8n")
        return await run_retention(
            app.state.core_calls, app.state.agent_client, store, settings.retention_days
        )

    @app.delete("/internal/calls/{call_id}", status_code=204)
    async def delete_call(call_id: UUID, request: Request) -> Response:
        """Delete a guest's call at their request, wherever a part of it is kept."""
        allow(request, "gateway")
        try:
            known = await forget_call(
                app.state.core_calls, app.state.agent_client, store, str(call_id)
            )
        except CallGoingOnError:
            raise HTTPException(status.HTTP_409_CONFLICT, "the call is still going on") from None
        except ServiceError as err:
            log.exception("could not delete a call", extra={"call_id": str(call_id)})
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "try again later") from err
        if not known:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such call")
        return Response(status_code=204)

    return app
