"""Core's internal REST API: menu, carts, read-back confirmation, orders.

Every route needs an internal bearer token, and each group of routes names the
callers it accepts. Each request runs in one transaction, so a change and its
outbox event commit or roll back together.

No ``from __future__ import annotations``: FastAPI reads these annotations at
runtime.
"""

import uuid
from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from orderbol_core.api.models import (
    AddLineIn,
    AvailabilityIn,
    CartOut,
    ConfirmationIn,
    CreateCartIn,
    ErrorOut,
    MenuItemOut,
    MenuOut,
    OrderOut,
    PlaceOrderIn,
    PolicyOut,
    ReadbackOut,
    ResolveIn,
    ResolveOut,
    SearchIn,
    SearchOut,
    SetNoteIn,
    StaffRequestIn,
    StaffRequestOut,
    TransitionIn,
    UpdateLineIn,
)
from orderbol_core.domain import policies
from orderbol_core.domain.confirmation import ConfirmationSigner
from orderbol_core.errors import EngineError
from orderbol_core.search import service as search
from orderbol_core.search.embedder import Embedder
from orderbol_core.store import carts, menu, orders
from orderbol_core.store.outbox import emit
from pycommon.auth import InternalAuth

# Callers per route group. Guest-facing flows reach core through MCP tools, the
# agent graph and the voice service; staff actions come through the gateway.
READERS = ("gateway", "mcp", "agent", "voice")
GUEST_FLOW = ("mcp", "agent", "voice")
STAFF = ("gateway",)

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"description": "Missing or unknown internal token"},
    403: {"description": "Caller not allowed on this route"},
    404: {"model": ErrorOut},
    409: {"model": ErrorOut},
    422: {"model": ErrorOut},
}


@dataclass(frozen=True)
class CoreDeps:
    engine: AsyncEngine
    signer: ConfirmationSigner
    auth: InternalAuth
    restaurant_slug: str
    embedder: Embedder | None = None


def install_error_handlers(app: FastAPI) -> None:
    async def engine_error(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, EngineError)
        body = {"error": {"code": exc.code, "message": exc.message, "details": exc.details}}
        return JSONResponse(body, status_code=exc.status_code)

    async def validation_error(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)
        # Echo where and why, never the rejected input itself (it may be guest text).
        errors = [
            {"loc": e.get("loc"), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()
        ]
        body = {
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "request is invalid",
                "details": {"errors": jsonable_encoder(errors)},
            }
        }
        return JSONResponse(body, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)

    app.add_exception_handler(EngineError, engine_error)
    app.add_exception_handler(RequestValidationError, validation_error)


def menu_router(deps: CoreDeps) -> APIRouter:
    router = APIRouter(tags=["menu"], responses=ERRORS)
    read = [Depends(deps.auth.require(*READERS))]

    @router.get("/menu", dependencies=read)
    async def get_menu() -> MenuOut:
        """The whole menu with Hindi names, option groups and availability."""
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            categories = await menu.load_menu(conn, restaurant.id)
        return MenuOut.of(restaurant, categories)

    @router.get("/menu/items/{item_id}", dependencies=read)
    async def get_menu_item(item_id: UUID) -> MenuItemOut:
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            item = await menu.get_menu_item(conn, restaurant.id, item_id)
        return MenuItemOut.of(item)

    @router.post("/menu/search", dependencies=read)
    async def search_menu(body: SearchIn) -> SearchOut:
        """Find dishes for a guest's request, hard filters first.

        Filters (explicit, plus any the guest's words imply) are applied in SQL
        before ranking, and sold-out dishes are never returned. Each hit says why
        it matched.
        """
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            result = await search.search(
                conn,
                restaurant.id,
                body.query,
                filters=body.filters.to_filters(),
                limit=body.limit,
                mode=search.Mode(body.mode),
                embedder=deps.embedder,
            )
        return SearchOut.of(result)

    @router.post("/menu/resolve", dependencies=read)
    async def resolve_dish(body: ResolveIn) -> ResolveOut:
        """Map a transcript fragment ("butar chikan") to the dish it names.

        ``ambiguous`` means: ask the guest which candidate they meant.
        """
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            resolution = await search.resolve(
                conn, restaurant.id, body.text, limit=body.limit, embedder=deps.embedder
            )
        return ResolveOut.of(resolution)

    @router.get("/policies/allergens", dependencies=read)
    async def allergen_policy() -> PolicyOut:
        """What the assistant may and may not say about allergens (I5)."""
        text = policies.ALLERGEN_POLICY
        return PolicyOut(key="allergens", version=policies.version_of(text), text=text)

    @router.patch(
        "/menu/items/{item_id}/availability",
        dependencies=[Depends(deps.auth.require(*STAFF))],
    )
    async def set_availability(item_id: UUID, body: AvailabilityIn) -> MenuItemOut:
        """Mark an item available or sold out (staff, via the gateway)."""
        async with deps.engine.begin() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            item = await menu.set_availability(conn, restaurant.id, item_id, body.available)
        return MenuItemOut.of(item)

    return router


def cart_router(deps: CoreDeps) -> APIRouter:
    router = APIRouter(
        prefix="/carts",
        tags=["carts"],
        responses=ERRORS,
        dependencies=[Depends(deps.auth.require(*GUEST_FLOW))],
    )

    @router.post("", status_code=status.HTTP_201_CREATED)
    async def create_cart(body: CreateCartIn) -> CartOut:
        """Open an empty cart for a table (dine-in) or for takeaway."""
        async with deps.engine.begin() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            cart = await carts.create_cart(
                conn,
                restaurant,
                channel=body.channel,
                table_number=body.table_number,
                phone_hash=body.phone_hash,
            )
        return CartOut.of(cart)

    @router.get("/{cart_id}")
    async def get_cart(cart_id: UUID) -> CartOut:
        """The cart priced from current menu data."""
        async with deps.engine.connect() as conn:
            cart = await carts.get_cart(conn, cart_id)
        return CartOut.of(cart)

    @router.post("/{cart_id}/lines")
    async def add_line(cart_id: UUID, body: AddLineIn) -> CartOut:
        """Add an item. Group defaults fill unchosen options; an identical line merges."""
        async with deps.engine.begin() as conn:
            cart = await carts.add_line(
                conn,
                cart_id,
                item_id=body.item_id,
                qty=body.qty,
                option_ids=body.option_ids,
                expected_version=body.expected_version,
            )
        return CartOut.of(cart)

    @router.patch("/{cart_id}/lines/{line_id}")
    async def update_line(cart_id: UUID, line_id: UUID, body: UpdateLineIn) -> CartOut:
        async with deps.engine.begin() as conn:
            cart = await carts.update_line(
                conn, cart_id, line_id, qty=body.qty, expected_version=body.expected_version
            )
        return CartOut.of(cart)

    @router.delete("/{cart_id}/lines/{line_id}")
    async def remove_line(
        cart_id: UUID,
        line_id: UUID,
        expected_version: Annotated[int | None, Query(ge=1)] = None,
    ) -> CartOut:
        async with deps.engine.begin() as conn:
            cart = await carts.remove_line(
                conn, cart_id, line_id, expected_version=expected_version
            )
        return CartOut.of(cart)

    @router.put("/{cart_id}/note")
    async def set_note(cart_id: UUID, body: SetNoteIn) -> CartOut:
        """Set the guest's note for the kitchen. Stored verbatim; it changes nothing else."""
        async with deps.engine.begin() as conn:
            cart = await carts.set_note(
                conn, cart_id, note=body.note, expected_version=body.expected_version
            )
        return CartOut.of(cart)

    @router.post("/{cart_id}/confirmation")
    async def request_confirmation(cart_id: UUID, body: ConfirmationIn) -> ReadbackOut:
        """Read-back text plus a signed token bound to this cart version and total.

        The token expires after the configured TTL and is void after any cart change.
        """
        async with deps.engine.begin() as conn:
            readback = await carts.request_confirmation(
                conn, deps.signer, cart_id, expected_version=body.expected_version
            )
        return ReadbackOut.of(readback)

    return router


def order_router(deps: CoreDeps) -> APIRouter:
    router = APIRouter(prefix="/orders", tags=["orders"], responses=ERRORS)

    @router.post(
        "",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(deps.auth.require(*GUEST_FLOW))],
        responses={200: {"model": OrderOut, "description": "Replay: this key's order"}},
    )
    async def place_order(body: PlaceOrderIn, response: Response) -> OrderOut:
        """Place the order the guest confirmed. 201 when created, 200 when replayed."""
        order, created = await orders.place_order(
            deps.engine,
            deps.signer,
            cart_id=body.cart_id,
            cart_version=body.cart_version,
            confirmation_token=body.confirmation_token,
            idempotency_key=body.idempotency_key,
        )
        if not created:
            response.status_code = status.HTTP_200_OK
        return OrderOut.of(order)

    @router.get("/{order_id}", dependencies=[Depends(deps.auth.require(*READERS))])
    async def get_order(order_id: UUID) -> OrderOut:
        async with deps.engine.connect() as conn:
            order = await orders.get_order(conn, order_id)
        return OrderOut.of(order)

    @router.post("/{order_id}/transitions", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def transition(order_id: UUID, body: TransitionIn) -> OrderOut:
        """Move an order along its lifecycle. 409 if stale or not allowed from its status."""
        async with deps.engine.begin() as conn:
            order = await orders.transition(
                conn, order_id, to=body.to, expected_version=body.expected_version
            )
        return OrderOut.of(order)

    return router


def staff_request_router(deps: CoreDeps) -> APIRouter:
    router = APIRouter(
        tags=["staff"],
        responses=ERRORS,
        dependencies=[Depends(deps.auth.require(*GUEST_FLOW))],
    )

    @router.post("/staff-requests", status_code=status.HTTP_201_CREATED)
    async def request_staff(body: StaffRequestIn) -> StaffRequestOut:
        """Ask a person to help this guest (allergy, complaint, the agent is stuck).

        Recorded as a ``staff.help_requested`` outbox event; the staff console reads it.
        """
        request_id = uuid.uuid4()
        async with deps.engine.begin() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            await emit(
                conn,
                aggregate_type="staff_request",
                aggregate_id=request_id,
                event_type="staff.help_requested",
                payload={
                    "restaurant": restaurant.slug,
                    "reason": body.reason,
                    "channel": body.channel,
                    "table_number": body.table_number,
                    "cart_id": body.cart_id,
                    "conversation_ref": body.conversation_ref,
                },
            )
        return StaffRequestOut(request_id=request_id, status="open")

    return router


def install_routes(app: FastAPI, deps: CoreDeps) -> None:
    install_error_handlers(app)
    app.include_router(menu_router(deps))
    app.include_router(cart_router(deps))
    app.include_router(order_router(deps))
    app.include_router(staff_request_router(deps))
