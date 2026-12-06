"""Core service entrypoint: ``uvicorn orderbol_core.main:create_app --factory``.

No ``from __future__ import annotations`` here: FastAPI must evaluate route
annotations that reference closure-scoped dependencies such as ``auth``.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI

from orderbol_core.db import create_engine, ping
from orderbol_core.settings import Settings
from pycommon.app import create_base_app
from pycommon.auth import InternalAuth

SERVICE = "core"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()  # values come from the environment
    engine = create_engine(settings.database_url)
    auth = InternalAuth(settings.caller_tokens())

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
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

    return app
