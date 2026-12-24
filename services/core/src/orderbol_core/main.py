"""Core service entrypoint: ``uvicorn orderbol_core.main:create_app --factory``.

No ``from __future__ import annotations`` here: FastAPI must evaluate route
annotations that reference closure-scoped dependencies such as ``auth``.
"""

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI

from orderbol_core.api.routes import CoreDeps, install_routes
from orderbol_core.db import create_engine, ping
from orderbol_core.domain.confirmation import Clock
from orderbol_core.relay import AsyncRedisPublisher, HttpGatewaySink, HttpN8nSink, OutboxRelay
from orderbol_core.search.embedder import E5OnnxEmbedder, Embedder, OpenAIEmbedder
from orderbol_core.settings import SearchSettings, Settings
from pycommon.app import create_base_app
from pycommon.auth import InternalAuth
from pycommon.settings import secret_value

SERVICE = "core"
log = logging.getLogger(__name__)


def build_embedder(settings: SearchSettings) -> Embedder | None:
    """The configured embedder, or None (lexical search only) with a warning."""
    if settings.embedding_provider == "none":
        return None
    if settings.embedding_provider == "openai":
        if settings.openai_api_key is None:
            log.warning("EMBEDDING_PROVIDER=openai but OPENAI_API_KEY is empty: vector search off")
            return None
        return OpenAIEmbedder(settings.openai_api_key.get_secret_value())
    local = E5OnnxEmbedder(settings.embedding_model_dir)
    if not local.available():
        log.warning("embedding model not downloaded (scripts/search.sh models): vector search off")
        return None
    return local


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock = time.time,
    embedder: Embedder | Literal["settings"] | None = "settings",
) -> FastAPI:
    """Build the app. ``clock`` drives confirmation-token expiry and ``embedder``
    replaces the configured one (tests inject both)."""
    settings = settings or Settings()  # values come from the environment
    engine = create_engine(settings.database_url)
    auth = InternalAuth(settings.caller_tokens())
    if embedder == "settings":
        embedder = build_embedder(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if embedder is not None:
            try:  # load the model now, not on a guest's first search
                await embedder.embed_query("namaste")
            except Exception:
                log.exception("embedder warm-up failed; searches will retry it")
        relay: OutboxRelay | None = None
        if settings.outbox_relay_enabled:
            core_token = secret_value(settings.internal_token_core)
            n8n_secret = secret_value(settings.n8n_webhook_secret)
            n8n_sink = (
                HttpN8nSink(settings.n8n_order_status_webhook_url, n8n_secret)
                if settings.n8n_order_status_webhook_url and n8n_secret
                else None
            )
            relay = OutboxRelay(
                engine,
                publisher=AsyncRedisPublisher(settings.redis_url),
                sink=HttpGatewaySink(settings.gateway_url, core_token) if core_token else None,
                n8n_sink=n8n_sink,
                poll_interval_s=settings.outbox_poll_ms / 1000.0,
            )
            relay.start()
        try:
            yield
        finally:
            if relay is not None:
                await relay.stop()
            await engine.dispose()

    async def db_ready() -> None:
        await ping(engine)

    app = create_base_app(
        service=SERVICE,
        settings=settings,
        readiness_checks={"postgres": db_ready},
        lifespan=lifespan,
    )
    app.state.engine = engine

    @app.get("/internal/whoami", tags=["internal"])
    async def whoami(
        caller: Annotated[str, Depends(auth.require("gateway", "mcp", "agent", "voice"))],
    ) -> dict[str, str]:
        """Echo the authenticated caller. Used to verify internal auth wiring."""
        return {"caller": caller}

    install_routes(
        app,
        CoreDeps(
            engine=engine,
            signer=settings.confirmation_signer(clock),
            auth=auth,
            restaurant_slug=settings.restaurant_slug,
            embedder=embedder,
            retention_days=settings.retention_days,
            phone_cipher=settings.phone_cipher(),
            alert_limits=settings.alert_limits(),
            demo_limits=settings.demo_limits(),
        ),
    )
    return app
