"""HTTP client for core's internal API (I1: the MCP server owns no data).

Every call carries this service's internal bearer token and the current
request id. Core's errors come back as ``CoreError`` with core's stable code;
a core that cannot be reached is ``CORE_UNAVAILABLE``.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import httpx2

from pycommon.log import request_id_var

log = logging.getLogger("orderbol.mcp.core")

UNAVAILABLE = "CORE_UNAVAILABLE"
UNEXPECTED = "CORE_ERROR"

Json = dict[str, Any]


class CoreError(Exception):
    def __init__(
        self, code: str, message: str, details: Json | None = None, status: int = 0
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details or {}
        self.status = status


class CoreClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 10.0,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx2.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"authorization": f"Bearer {token}"},
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(
        self, method: str, path: str, *, json: Json | None = None, params: Json | None = None
    ) -> Json:
        headers = {}
        request_id = request_id_var.get()
        if request_id:
            headers["x-request-id"] = request_id
        try:
            resp = await self._client.request(
                method, path, json=json, params=params, headers=headers
            )
        except httpx2.HTTPError as exc:
            log.warning("core unreachable", extra={"path": path, "error": type(exc).__name__})
            raise CoreError(UNAVAILABLE, "the restaurant system is not answering") from exc
        if resp.status_code < 400:
            body: Json = resp.json()
            return body
        try:
            error = resp.json()["error"]
            code, message = str(error["code"]), str(error["message"])
            details = error.get("details") or {}
        except (ValueError, KeyError, TypeError):
            # 401/403 from the auth layer, or a 5xx: never pass core's internals on.
            log.error("core error", extra={"path": path, "status": resp.status_code})
            raise CoreError(UNEXPECTED, "the restaurant system refused the request") from None
        raise CoreError(code, message, details, resp.status_code)

    # ---------- menu ----------

    async def menu(self) -> Json:
        return await self._request("GET", "/menu")

    async def item(self, item_id: UUID) -> Json:
        return await self._request("GET", f"/menu/items/{item_id}")

    async def search(self, body: Json) -> Json:
        return await self._request("POST", "/menu/search", json=body)

    async def resolve(self, body: Json) -> Json:
        return await self._request("POST", "/menu/resolve", json=body)

    async def allergen_policy(self) -> Json:
        return await self._request("GET", "/policies/allergens")

    # ---------- carts ----------

    async def create_cart(self, body: Json) -> Json:
        return await self._request("POST", "/carts", json=body)

    async def cart(self, cart_id: UUID) -> Json:
        return await self._request("GET", f"/carts/{cart_id}")

    async def add_line(self, cart_id: UUID, body: Json) -> Json:
        return await self._request("POST", f"/carts/{cart_id}/lines", json=body)

    async def update_line(self, cart_id: UUID, line_id: UUID, body: Json) -> Json:
        return await self._request("PATCH", f"/carts/{cart_id}/lines/{line_id}", json=body)

    async def remove_line(self, cart_id: UUID, line_id: UUID, expected_version: int) -> Json:
        return await self._request(
            "DELETE",
            f"/carts/{cart_id}/lines/{line_id}",
            params={"expected_version": expected_version},
        )

    async def request_confirmation(self, cart_id: UUID, expected_version: int) -> Json:
        return await self._request(
            "POST",
            f"/carts/{cart_id}/confirmation",
            json={"expected_version": expected_version},
        )

    # ---------- orders ----------

    async def place_order(self, body: Json) -> Json:
        return await self._request("POST", "/orders", json=body)

    async def order(self, order_id: UUID) -> Json:
        return await self._request("GET", f"/orders/{order_id}")

    # ---------- staff ----------

    async def request_staff(self, body: Json) -> Json:
        return await self._request("POST", "/staff-requests", json=body)

    # ---------- contacts (P09) ----------

    async def upsert_contact(self, body: Json) -> Json:
        return await self._request("POST", "/contacts", json=body)

    async def attach_cart_contact(self, cart_id: UUID, body: Json) -> Json:
        return await self._request("PUT", f"/carts/{cart_id}/contact", json=body)

    async def attach_order_contact(self, order_id: UUID, body: Json) -> Json:
        return await self._request("PUT", f"/orders/{order_id}/contact", json=body)
