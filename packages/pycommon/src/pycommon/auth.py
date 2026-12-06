"""Internal service-to-service bearer authentication.

Each caller service has its own token, configured as ``INTERNAL_TOKEN_<CALLER>``.
A receiving service builds an ``InternalAuth`` from the tokens it accepts and
protects routes with ``auth.require("mcp", "agent")``. Unknown or missing
tokens get 401; a known caller that a route does not allow gets 403.
"""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable, Mapping

from fastapi import HTTPException, Request, status
from pydantic import SecretStr

from pycommon.settings import MIN_SECRET_LENGTH

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


class InternalAuth:
    """Map bearer tokens to caller names and guard routes by caller."""

    def __init__(self, tokens: Mapping[str, SecretStr | None]) -> None:
        self._tokens: dict[str, bytes] = {}
        for caller, secret in tokens.items():
            if secret is None:
                continue
            value = secret.get_secret_value()
            if len(value) < MIN_SECRET_LENGTH:
                raise ValueError(
                    f"internal token for caller {caller!r} must be at least "
                    f"{MIN_SECRET_LENGTH} characters"
                )
            self._tokens[caller] = value.encode()
        seen: set[bytes] = set()
        for value_bytes in self._tokens.values():
            if value_bytes in seen:
                raise ValueError("two callers share the same internal token")
            seen.add(value_bytes)

    @property
    def callers(self) -> frozenset[str]:
        return frozenset(self._tokens)

    def identify(self, authorization: str | None) -> str | None:
        """Return the caller name for an ``Authorization`` header, or None."""
        if not authorization:
            return None
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        presented = token.strip().encode()
        match: str | None = None
        # Compare against every token so timing does not reveal which caller matched.
        for caller, expected in self._tokens.items():
            if hmac.compare_digest(presented, expected):
                match = caller
        return match

    def require(self, *allowed: str) -> Callable[[Request], Awaitable[str]]:
        """FastAPI dependency: the request must come from one of ``allowed``."""
        unknown = set(allowed) - self.callers
        if not allowed or unknown:
            raise ValueError(f"route allows callers with no configured token: {sorted(unknown)}")
        allowed_set = frozenset(allowed)

        async def dependency(request: Request) -> str:
            caller = self.identify(request.headers.get("authorization"))
            if caller is None:
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED,
                    detail="missing or invalid internal token",
                    headers=_UNAUTHORIZED_HEADERS,
                )
            if caller not in allowed_set:
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, detail=f"caller {caller!r} not allowed"
                )
            request.state.internal_caller = caller
            return caller

        return dependency
