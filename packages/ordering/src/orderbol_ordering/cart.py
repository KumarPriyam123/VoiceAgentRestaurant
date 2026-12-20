"""One guest's cart as code drives it over MCP: versions, the read-back and placing.

Both the agent's graph (pipeline A) and the realtime call (pipeline B) order through
these functions, so a model's arguments never include a cart id, a version, a token
or an idempotency key, and both pipelines obey the same read-back rules (I3, I4).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from orderbol_ordering.tools import CART_TOOLS, CODE_OWNED_ARGS, ToolResult

IDEMPOTENCY_NAMESPACE = uuid.UUID("6f1d7a52-3c0e-4f43-9d55-8a1f0b4e2c11")
# place_order refusals that a fresh read-back can fix
RETRY_PLACE = frozenset({"VERSION_CONFLICT", "PRICE_CHANGED", "INVALID_TOKEN"})

ToolCaller = Callable[[str, dict[str, Any]], Awaitable[ToolResult]]


class CartSession:
    """The open cart; tracks whether anything changed it."""

    def __init__(
        self,
        *,
        channel: str,
        table_number: int | None = None,
        phone_hash: str | None = None,
        cart_id: str | None = None,
        version: int | None = None,
        cart: dict[str, Any] | None = None,
    ) -> None:
        self.channel = channel
        self.table_number = table_number
        self.phone_hash = phone_hash
        self.cart_id = cart_id
        self.version = version
        self.cart = cart
        self.changed = False

    def update(self, cart: dict[str, Any]) -> None:
        if cart.get("id") != self.cart_id or cart.get("version") != self.version:
            self.changed = True
        self.cart_id = cart["id"]
        self.version = cart["version"]
        self.cart = cart

    def close(self) -> None:
        """The cart was ordered: the next dish opens a new one."""
        self.cart_id = None
        self.version = None
        self.cart = None

    async def run(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        call: ToolCaller,
        code_call: ToolCaller | None = None,
    ) -> ToolResult:
        """A tool call a model asked for, with the arguments code owns filled in.
        The first ``add_to_cart`` opens the cart (through ``code_call``)."""
        args = {k: v for k, v in arguments.items() if k not in CODE_OWNED_ARGS}
        if name in CART_TOOLS:
            if self.cart_id is None:
                if name != "add_to_cart":
                    return ToolResult(
                        False, {"code": "EMPTY_CART", "message": "The cart is empty."}
                    )
                body: dict[str, Any] = {"channel": self.channel}
                if self.table_number:
                    body["table_number"] = self.table_number
                if self.phone_hash:
                    body["phone_hash"] = self.phone_hash
                created = await (code_call or call)("create_cart", body)
                if not created.ok:
                    return created
                self.update(created.data)
            args["cart_id"] = self.cart_id
            if name != "view_cart":
                args["expected_version"] = self.version
        result = await call(name, args)
        if name in CART_TOOLS:
            if result.ok:
                self.update(result.data)
            elif isinstance(result.data.get("cart"), dict):
                self.update(result.data["cart"])
        return result


@dataclass(frozen=True)
class ReadbackResult:
    result: ToolResult
    # the cart as core has it now, when it had changed under us
    fresh_cart: dict[str, Any] | None


async def request_readback(
    cart_id: str, version: int | None, *, call: ToolCaller
) -> ReadbackResult:
    """Core's read-back of the cart and the token that places exactly that cart. If the
    cart changed meanwhile, the read-back is of the cart as it is now."""
    fresh: dict[str, Any] | None = None
    result = ToolResult(False, {"code": "TOOL_ERROR"})
    for _ in range(2):
        result = await call(
            "request_confirmation", {"cart_id": cart_id, "expected_version": version}
        )
        if result.ok or result.code != "VERSION_CONFLICT":
            break
        seen = result.data.get("cart")
        if not isinstance(seen, dict):
            break
        fresh = seen
        version = seen["version"]
    return ReadbackResult(result, fresh)


def place_arguments(conversation_id: str, cart_id: str, version: int, token: str) -> dict[str, Any]:
    """Arguments of ``place_order``. The key depends only on the conversation and the
    read-back, so a retry of the same confirmation returns the same order (I4)."""
    return {
        "cart_id": cart_id,
        "cart_version": version,
        "confirmation_token": token,
        "idempotency_key": str(uuid.uuid5(IDEMPOTENCY_NAMESPACE, f"{conversation_id}:{token}")),
    }


def cart_view(cart: dict[str, Any] | None) -> dict[str, Any] | None:
    """The cart as the guest's screen shows it."""
    if not cart:
        return None
    return {
        "id": cart["id"],
        "version": cart["version"],
        "lines": [
            {
                "item_id": line["item_id"],
                "name_en": line["name_en"],
                "qty": line["qty"],
                "options": [o["slug"] for o in line.get("options", [])],
                "line_total_paise": line["line_total_paise"],
            }
            for line in cart.get("lines", [])
        ],
        "total_paise": cart["totals"]["total_paise"],
    }
