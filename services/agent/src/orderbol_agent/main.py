"""Agent service entrypoint: ``uvicorn orderbol_agent.main:create_app --factory``."""

from __future__ import annotations

from fastapi import FastAPI

from orderbol_agent.settings import Settings
from pycommon.app import create_base_app

SERVICE = "agent"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()  # values come from the environment
    return create_base_app(service=SERVICE, settings=settings)
