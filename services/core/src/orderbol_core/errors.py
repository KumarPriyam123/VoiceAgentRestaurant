"""Engine errors. The API turns each into ``{"error": {"code", "message", "details"}}``.

Codes are stable strings that callers (MCP tools, the agent graph) branch on.
"""

from __future__ import annotations

from typing import Any


class EngineError(Exception):
    status_code = 400

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class NotFoundError(EngineError):
    status_code = 404


class ForbiddenError(EngineError):
    """The caller's guest has no right to this (an unknown or used invite)."""

    status_code = 403


class LimitError(EngineError):
    """Allowed in principle, but not again today."""

    status_code = 429


class ConflictError(EngineError):
    """The request is valid but the current state refuses it (stale, closed, unavailable)."""

    status_code = 409


class InvalidError(EngineError):
    """The request breaks a business rule (options, quantity, size of the cart)."""

    status_code = 422


class ServiceUnavailableError(EngineError):
    """A required feature or secret is not configured."""

    status_code = 503
