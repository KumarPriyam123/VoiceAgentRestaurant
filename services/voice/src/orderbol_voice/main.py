"""Voice service entrypoint: ``uvicorn orderbol_voice.main:create_app --factory``."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Query, WebSocket

from orderbol_voice.clients import AgentClient, CallsClient, HttpAgent, HttpCalls, ServiceError
from orderbol_voice.endpoint import EndpointConfig
from orderbol_voice.engines import ElevenLabsStt, SarvamStt, SarvamTts, Stt, Tts
from orderbol_voice.lag import LagMonitor
from orderbol_voice.session import CallSession, SessionDeps
from orderbol_voice.settings import Settings
from orderbol_voice.vad import EnergyVad, SileroVad, Vad, silero_is_valid, silero_path
from pycommon.app import create_base_app
from pycommon.settings import secret_value

SERVICE = "voice"
log = logging.getLogger("orderbol.voice")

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
) -> FastAPI:
    settings = settings or Settings()  # values come from the environment
    token = secret_value(settings.internal_token_voice)
    lag = LagMonitor()
    open_calls: set[CallSession] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            core = calls or HttpCalls(settings.core_url, token)
            brain = agent or HttpAgent(settings.agent_url, token)
            stack.push_async_callback(core.aclose)
            stack.push_async_callback(brain.aclose)
            problems: list[str] = []
            speech_in, speech_out = stt, tts
            if speech_in is None:
                keyterms: list[str] = []
                try:
                    keyterms = await core.dish_names()
                except ServiceError:
                    log.warning("menu unavailable: speech-to-text runs without dish names")
                speech_in, problem = build_stt(settings, keyterms)
                problems += [problem] if problem else []
            if speech_out is None:
                speech_out, problem = build_tts(settings)
                problems += [problem] if problem else []
            for engine in (speech_in, speech_out):
                if engine is not None:
                    stack.push_async_callback(engine.aclose)
            app.state.deps = None
            if speech_in is not None and speech_out is not None:
                app.state.deps = SessionDeps(
                    stt=speech_in,
                    tts=speech_out,
                    agent=brain,
                    calls=core,
                    vad=vad or build_vad(settings),
                    recordings=Path(settings.voice_recordings_dir),
                    endpoint=EndpointConfig(
                        threshold=settings.vad_threshold,
                        min_speech_ms=settings.vad_min_speech_ms,
                        silence_ms=settings.vad_silence_ms,
                    ),
                    max_call_s=settings.call_max_seconds,
                    idle_s=settings.call_idle_seconds,
                    retention_days=settings.retention_days,
                )
            else:
                log.warning("voice not ready", extra={"problems": problems})
            lag.start()
            stack.push_async_callback(lag.stop)
            yield

    app = create_base_app(service=SERVICE, settings=settings, lifespan=lifespan)
    app.state.lag = lag
    app.state.open_calls = open_calls

    @app.websocket("/ws/call")
    async def call(
        ws: WebSocket,
        table: Annotated[int | None, Query(ge=1, le=999)] = None,
    ) -> None:
        """One guest call. See docs/voice-protocol.md."""
        if ws.headers.get("origin") not in settings.origins:
            await ws.close(POLICY_VIOLATION)
            return
        deps: SessionDeps | None = app.state.deps
        if deps is None or len(open_calls) >= settings.voice_max_sessions:
            # Accept first: a browser sees the close code (a refused handshake is opaque).
            await ws.accept()
            reason = "not configured" if deps is None else "busy"
            await ws.close(TRY_AGAIN_LATER, reason)
            return
        session = CallSession(
            ws,
            deps,
            channel="dine_in" if table is not None else "takeaway",
            table_number=table,
        )
        open_calls.add(session)
        try:
            await session.run()
        finally:
            open_calls.discard(session)

    return app
