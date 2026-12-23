"""Voice service entrypoint: ``uvicorn orderbol_voice.main:create_app --factory``."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, status
from starlette.responses import Response

from orderbol_ordering.tools import HttpMcp, McpConnector
from orderbol_voice.base import BaseCall, CallLimits
from orderbol_voice.clients import AgentClient, CallsClient, HttpAgent, HttpCalls, ServiceError
from orderbol_voice.endpoint import EndpointConfig
from orderbol_voice.engines import ElevenLabsStt, SarvamStt, SarvamTts, Stt, Tts
from orderbol_voice.jobs import LocalJobs, SqsJobs
from orderbol_voice.lag import LagMonitor
from orderbol_voice.realtime import RealtimeCall, RealtimeDeps
from orderbol_voice.realtime_client import RealtimeClient
from orderbol_voice.realtime_prompt import RealtimeConfig
from orderbol_voice.retention import build_store, run_retention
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
POLICY_VIOLATION = 1008
TRY_AGAIN_LATER = 1013


def build_stt(settings: Settings, keyterms: list[str]) -> tuple[Stt | None, str]:
    if settings.voice_stt == "elevenlabs":
        if settings.elevenlabs_api_key is None:
            return None, "ELEVENLABS_API_KEY is not set"
        if not settings.elevenlabs_training_opt_out:
            return None, "guest audio goes to ElevenLabs only with ELEVENLABS_TRAINING_OPT_OUT=true"
        return ElevenLabsStt(secret_value(settings.elevenlabs_api_key), keyterms), ""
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
                speech_in, problem = build_stt(settings, dishes)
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
                max_call_s=settings.call_max_seconds,
                idle_s=settings.call_idle_seconds,
                retention_days=settings.retention_days,
            )
            app.state.core_calls = core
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

    async def admit(ws: WebSocket, *, ready: bool) -> bool:
        if ws.headers.get("origin") not in settings.origins:
            await ws.close(POLICY_VIOLATION)
            return False
        if not ready or len(open_calls) >= settings.voice_max_sessions:
            # Accept first: a browser sees the close code (a refused handshake is opaque).
            await ws.accept()
            await ws.close(TRY_AGAIN_LATER, "busy" if ready else "not configured")
            return False
        return True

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
    ) -> None:
        """One guest call, pipeline A. See docs/voice-protocol.md."""
        deps: SessionDeps | None = app.state.deps
        if await admit(ws, ready=deps is not None) and deps is not None:
            channel = "dine_in" if table is not None else "takeaway"
            await run(CallSession(ws, deps, channel=channel, table_number=table, script_id=script))

    @app.websocket("/ws/realtime")
    async def realtime_call(
        ws: WebSocket,
        table: Annotated[int | None, Query(ge=1, le=999)] = None,
        script: Annotated[str | None, Query(pattern=SCRIPT_ID)] = None,
    ) -> None:
        """One guest call, pipeline B. See docs/voice-protocol.md."""
        deps: RealtimeDeps | None = app.state.realtime_deps
        if await admit(ws, ready=deps is not None) and deps is not None:
            channel = "dine_in" if table is not None else "takeaway"
            await run(RealtimeCall(ws, deps, channel=channel, table_number=table, script_id=script))

    @app.get("/internal/recordings/{call_id}/{track}")
    async def recording(
        call_id: UUID,
        track: Literal["guest", "assistant"],
        request: Request,
    ) -> Response:
        """Serve a consented call track strictly to the gateway (P10, I7)."""
        if settings.internal_token_gateway is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="gateway internal token is not configured",
            )
        auth = InternalAuth({"gateway": settings.internal_token_gateway})
        caller = auth.identify(request.headers.get("authorization"))
        if caller != "gateway":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="missing or invalid internal token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        found = await store.serve(str(call_id), track, request.headers.get("range"))
        if found is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="recording not found")
        return found

    @app.post("/internal/retention")
    async def trigger_retention(request: Request) -> dict[str, int]:
        """Run DPDP call/recording retention sweep (scheduled from n8n in P11, I7)."""
        configured = {
            name: tok
            for name, tok in (
                ("gateway", settings.internal_token_gateway),
                ("n8n", settings.internal_token_n8n),
            )
            if tok is not None
        }
        if not configured:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="retention internal tokens are not configured",
            )
        caller = InternalAuth(configured).identify(request.headers.get("authorization"))
        if caller not in configured:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="missing or invalid internal token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        core_calls: CallsClient = app.state.core_calls
        return await run_retention(core_calls, store, settings.retention_days)

    return app
