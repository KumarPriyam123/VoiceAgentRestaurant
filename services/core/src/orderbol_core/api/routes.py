"""Core's internal REST API: menu, carts, read-back confirmation, orders.

Every route needs an internal bearer token, and each group of routes names the
callers it accepts. Each request runs in one transaction, so a change and its
outbox event commit or roll back together.

No ``from __future__ import annotations``: FastAPI reads these annotations at
runtime.
"""

import datetime as dt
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
    CallCreated,
    CallDetailOut,
    CallEndIn,
    CallFlagIn,
    CallIn,
    CallLogOut,
    CallMarksIn,
    CallSummaryIn,
    CallSummaryOut,
    CallTurnIn,
    CallTurnOut,
    CartContactOut,
    CartOut,
    ConfirmationIn,
    ContactIn,
    ContactOut,
    CreateCartIn,
    DailyReportOut,
    DashboardSummaryOut,
    ErrorOut,
    InboundWhatsappIn,
    InboundWhatsappOut,
    InviteCreatedOut,
    InviteIn,
    InviteListOut,
    InviteOut,
    MenuItemOut,
    MenuOut,
    N8nDedupeIn,
    N8nDedupeOut,
    NotificationIn,
    NotificationOut,
    OpsReportOut,
    OrderContactOut,
    OrderListOut,
    OrderOut,
    OutboxEventListOut,
    OutboxEventOut,
    PassIn,
    PassOut,
    PaymentLinkIn,
    PaymentLinkOut,
    PaymentWebhookIn,
    PaymentWebhookOut,
    PlaceOrderIn,
    PolicyOut,
    ReadbackOut,
    RedeemIn,
    ResolveIn,
    ResolveOut,
    RetentionOut,
    SearchIn,
    SearchOut,
    SetNoteIn,
    StaffOrderOut,
    StaffRequestIn,
    StaffRequestOut,
    StageLatency,
    TopItemOut,
    TransitionIn,
    UpdateLineIn,
    WhatsappTargetOut,
)
from orderbol_core.domain import policies
from orderbol_core.domain.confirmation import ConfirmationSigner
from orderbol_core.domain.phone import PhoneCipher
from orderbol_core.errors import EngineError, InvalidError, ServiceUnavailableError
from orderbol_core.schema import ORDER_STATUSES
from orderbol_core.search import service as search
from orderbol_core.search.embedder import Embedder
from orderbol_core.store import automations, calls, carts, contacts, demo, menu, ops, orders
from orderbol_core.store.demo import DemoLimits
from orderbol_core.store.ops import AlertLimits
from orderbol_core.store.outbox import emit, list_events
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
    alert_limits: AlertLimits
    demo_limits: DemoLimits
    embedder: Embedder | None = None
    retention_days: int = 30
    phone_cipher: PhoneCipher | None = None


def _require_cipher(deps: CoreDeps) -> PhoneCipher:
    if deps.phone_cipher is None:
        raise ServiceUnavailableError(
            "PHONE_CIPHER_UNCONFIGURED",
            "phone hashing/encryption keys are not configured",
            {},
        )
    return deps.phone_cipher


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

    @router.put("/{cart_id}/contact")
    async def attach_cart_contact(cart_id: UUID, body: ContactIn) -> CartContactOut:
        """Attach a consented WhatsApp number to an open cart (hashed + encrypted)."""
        cipher = _require_cipher(deps)
        async with deps.engine.begin() as conn:
            cart, contact = await contacts.attach_cart_contact(
                conn, cipher, cart_id, phone=body.phone, whatsapp_consent=body.whatsapp_consent
            )
        return CartContactOut(
            cart=CartOut.of(cart),
            contact=ContactOut(
                phone_hash=contact.phone_hash,
                masked_phone=contact.masked_phone,
                whatsapp_consent=contact.whatsapp_consent,
            ),
        )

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

    @router.get("", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def list_orders(
        status: Annotated[str | None, Query(max_length=120)] = None,
        since: Annotated[dt.datetime | None, Query()] = None,
        today_only: bool = False,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ) -> OrderListOut:
        """List orders for kitchen board and reconnect resync (staff via gateway)."""
        statuses: tuple[str, ...] | None = None
        if status is not None and status.strip():
            parts = tuple(s.strip() for s in status.split(",") if s.strip())
            unknown = [s for s in parts if s not in ORDER_STATUSES]
            if unknown:
                raise InvalidError(
                    "INVALID_STATUS_FILTER",
                    "unknown order status filter",
                    {"unknown": unknown, "allowed": list(ORDER_STATUSES)},
                )
            statuses = parts
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            rows = await orders.list_orders(
                conn,
                restaurant.id,
                restaurant.timezone,
                statuses=statuses,
                since=since,
                today_only=today_only,
                limit=limit,
            )
        return OrderListOut(
            orders=[StaffOrderOut.of_staff(o) for o in rows],
            server_time=dt.datetime.now(dt.UTC),
        )

    @router.get("/{order_id}", dependencies=[Depends(deps.auth.require(*READERS))])
    async def get_order(order_id: UUID) -> OrderOut:
        async with deps.engine.connect() as conn:
            order = await orders.get_order(conn, order_id)
        return OrderOut.of(order)

    @router.post("/{order_id}/transitions", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def transition(order_id: UUID, body: TransitionIn) -> StaffOrderOut:
        """Move an order along its lifecycle. 409 if stale or not allowed from its status."""
        async with deps.engine.begin() as conn:
            order = await orders.transition(
                conn, order_id, to=body.to, expected_version=body.expected_version
            )
        return StaffOrderOut.of_staff(order)

    @router.put("/{order_id}/contact", dependencies=[Depends(deps.auth.require(*GUEST_FLOW))])
    async def attach_order_contact(order_id: UUID, body: ContactIn) -> OrderContactOut:
        """Attach a consented WhatsApp number to a placed order (emits outbox event)."""
        cipher = _require_cipher(deps)
        async with deps.engine.begin() as conn:
            order, contact = await contacts.attach_order_contact(
                conn, cipher, order_id, phone=body.phone, whatsapp_consent=body.whatsapp_consent
            )
        return OrderContactOut(
            order=OrderOut.of(order),
            contact=ContactOut(
                phone_hash=contact.phone_hash,
                masked_phone=contact.masked_phone,
                whatsapp_consent=contact.whatsapp_consent,
            ),
        )

    @router.get("/{order_id}/whatsapp-target", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def whatsapp_target(order_id: UUID) -> WhatsappTargetOut:
        """Order details + decrypted WhatsApp phone (gateway only, consent required)."""
        cipher = _require_cipher(deps)
        async with deps.engine.connect() as conn:
            target = await orders.get_whatsapp_target(conn, cipher, order_id)
        return WhatsappTargetOut(
            order=OrderOut.of(target.order),
            consented=target.consented,
            phone=target.phone,
            last_inbound_at=target.last_inbound_at,
            payment_link_id=target.payment_link_id,
            payment_link_url=target.payment_link_url,
            payment_link_expires_at=target.payment_link_expires_at,
            placed_notified_at=target.placed_notified_at,
            paid_notified_at=target.paid_notified_at,
        )

    @router.post("/{order_id}/payment-link", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def save_payment_link(order_id: UUID, body: PaymentLinkIn) -> PaymentLinkOut:
        """Store a Razorpay test-mode payment link idempotently."""
        async with deps.engine.begin() as conn:
            saved = await orders.save_payment_link(
                conn,
                order_id,
                payment_link_id=body.payment_link_id,
                payment_link_url=body.payment_link_url,
                expires_at=body.expires_at,
            )
        return PaymentLinkOut(
            order_id=saved.order_id,
            payment_link_id=saved.payment_link_id,
            payment_link_url=saved.payment_link_url,
            expires_at=saved.expires_at,
            created=saved.created,
        )

    @router.post("/{order_id}/notifications", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def mark_notified(order_id: UUID, body: NotificationIn) -> NotificationOut:
        """Record that a WhatsApp confirmation was sent (idempotent)."""
        async with deps.engine.begin() as conn:
            newly_marked = await orders.mark_notified(conn, order_id, kind=body.kind)
        return NotificationOut(order_id=order_id, kind=body.kind, newly_marked=newly_marked)

    return router


def staff_request_router(deps: CoreDeps) -> APIRouter:
    router = APIRouter(
        tags=["staff"],
        responses=ERRORS,
        dependencies=[Depends(deps.auth.require(*READERS))],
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

    @router.get("/events", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def get_events(
        after_id: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ) -> OutboxEventListOut:
        """Outbox events strictly after ``after_id`` for SSE Last-Event-ID replay."""
        async with deps.engine.connect() as conn:
            rows, latest_id = await list_events(conn, after_id=after_id, limit=limit)
        return OutboxEventListOut(
            events=[
                OutboxEventOut(
                    event_id=r.event_id,
                    aggregate_type=r.aggregate_type,
                    aggregate_id=r.aggregate_id,
                    event_type=r.event_type,
                    payload=r.payload,
                    created_at=r.created_at,
                )
                for r in rows
            ],
            latest_event_id=latest_id,
        )

    @router.get("/dashboard/summary", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def dashboard_summary() -> DashboardSummaryOut:
        """Owner dashboard metrics: today's orders, test-mode revenue, voice latency (I2, I6)."""
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            today_orders = await orders.summarize_today(conn, restaurant.id, restaurant.timezone)
            calls_today = await calls.count_calls_today(conn, restaurant)
            recent_calls = await calls.list_calls(conn, restaurant, limit=200)
        return DashboardSummaryOut(
            business_date=today_orders.business_date,
            orders_today=today_orders.orders_today,
            by_status=today_orders.by_status,
            paid_orders_today=today_orders.paid_orders_today,
            test_revenue_paise_today=today_orders.test_revenue_paise_today,
            gross_orders_paise_today=today_orders.gross_orders_paise_today,
            calls_today=calls_today,
            latency_ms={
                stage: StageLatency.model_validate(v)
                for stage, v in calls.latency_summary(recent_calls).items()
            },
        )

    return router


VOICE = ("voice",)


def _summary(row: calls.CallRow) -> CallSummaryOut:
    return CallSummaryOut(
        id=row.id,
        pipeline=row.pipeline,
        channel=row.channel,
        table_number=row.table_number,
        started_at=row.started_at,
        ended_at=row.ended_at,
        consent_played=row.consent_played,
        outcome=row.outcome,
        cart_id=row.cart_id,
        recording_path=row.recording_path,
        turns=row.turns,
        latency_marks=row.latency_marks,
        cost_estimate_paise=row.cost_estimate_paise,
        script_id=row.script_id,
        line=row.line,
        flagged_for_review=row.flagged_for_review,
        review_note=row.review_note,
        flagged_at=row.flagged_at,
    )


def call_router(deps: CoreDeps) -> APIRouter:
    """Calls (I7): the voice service records; staff read the call log."""
    router = APIRouter(tags=["calls"], responses=ERRORS)
    voice = [Depends(deps.auth.require(*VOICE))]

    @router.post("/calls", status_code=status.HTTP_201_CREATED, dependencies=voice)
    async def create_call(body: CallIn) -> CallCreated:
        async with deps.engine.begin() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            call_id = await calls.create_call(
                conn,
                restaurant,
                pipeline=body.pipeline,
                channel=body.channel,
                table_number=body.table_number,
                script_id=body.script_id,
                line=body.line,
            )
        return CallCreated(call_id=call_id)

    @router.post("/calls/{call_id}/consent", status_code=204, dependencies=voice)
    async def consent(call_id: UUID) -> Response:
        """The recording notice has played to the end; storing may start."""
        async with deps.engine.begin() as conn:
            await calls.mark_consent(conn, call_id)
        return Response(status_code=204)

    @router.post("/calls/{call_id}/turns", status_code=201, dependencies=voice)
    async def add_turn(call_id: UUID, body: CallTurnIn) -> CallTurnOut:
        async with deps.engine.begin() as conn:
            seq = await calls.add_turn(
                conn,
                call_id,
                role=body.role,
                text=body.text,
                started_at=body.started_at,
                ended_at=body.ended_at,
            )
        return CallTurnOut(seq=seq)

    @router.post("/calls/{call_id}/marks", status_code=204, dependencies=voice)
    async def add_marks(call_id: UUID, body: CallMarksIn) -> Response:
        entry: dict[str, Any] = {"turn": body.turn, "truncated": body.truncated}
        entry.update((str(name), ms) for name, ms in body.marks.items())
        async with deps.engine.begin() as conn:
            await calls.add_marks(conn, call_id, entry)
        return Response(status_code=204)

    @router.post("/calls/{call_id}/end", status_code=204, dependencies=voice)
    async def end_call(call_id: UUID, body: CallEndIn) -> Response:
        async with deps.engine.begin() as conn:
            await calls.end_call(
                conn,
                call_id,
                outcome=body.outcome,
                cart_id=body.cart_id,
                recording_path=body.recording_path,
                cost_estimate_paise=body.cost_estimate_paise,
                usage=body.usage.model_dump(mode="json") if body.usage else None,
            )
        return Response(status_code=204)

    @router.put("/calls/{call_id}/summary", status_code=204, dependencies=voice)
    async def save_summary(call_id: UUID, body: CallSummaryIn) -> Response:
        """What happened in a finished call, in a sentence or two. The first one stays."""
        async with deps.engine.begin() as conn:
            await calls.set_summary(
                conn,
                call_id,
                summary=body.summary,
                usage=body.usage.model_dump(mode="json"),
                cost_estimate_paise=body.cost_estimate_paise,
            )
        return Response(status_code=204)

    @router.get("/calls", dependencies=[Depends(deps.auth.require("gateway", "voice"))])
    async def call_log(
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        pipeline: Annotated[str | None, Query(pattern="^[ABC]$")] = None,
        flagged: bool | None = None,
        line: Annotated[str | None, Query(pattern="^(browser|phone)$")] = None,
    ) -> CallLogOut:
        """Recent calls, newest first, with p50/p95 per stage over the calls listed."""
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            rows = await calls.list_calls(
                conn, restaurant, limit=limit, pipeline=pipeline, flagged=flagged, line=line
            )
        return CallLogOut(
            calls=[_summary(r) for r in rows],
            latency_ms={
                stage: StageLatency.model_validate(v)
                for stage, v in calls.latency_summary(rows).items()
            },
        )

    @router.patch("/calls/{call_id}/flag", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def flag_call(call_id: UUID, body: CallFlagIn) -> CallSummaryOut:
        """Flag or unflag a call for owner review."""
        async with deps.engine.begin() as conn:
            row = await calls.set_flag(conn, call_id, flagged=body.flagged, note=body.note)
        return _summary(row)

    @router.get("/calls/{call_id}", dependencies=[Depends(deps.auth.require("gateway", "voice"))])
    async def call_detail(call_id: UUID) -> CallDetailOut:
        async with deps.engine.connect() as conn:
            row, transcript = await calls.get_call(conn, call_id)
        return CallDetailOut(
            **_summary(row).model_dump(),
            going_on=calls.going_on(row.started_at, row.ended_at),
            transcript=transcript,
            usage=row.usage,
            summary=row.summary,
        )

    @router.delete("/calls/{call_id}", status_code=204, dependencies=voice)
    async def delete_call(call_id: UUID) -> Response:
        """Delete a guest's data at their request. Voice has deleted the recording before."""
        async with deps.engine.begin() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            reserve = deps.demo_limits.call_reserve_paise
            await calls.delete_call(conn, restaurant, call_id, unknown_cost_paise=reserve)
        return Response(status_code=204)

    @router.post("/calls/retention", dependencies=voice)
    async def retention() -> RetentionOut:
        """Delete calls (and transcripts) older than RETENTION_DAYS. Scheduled from n8n."""
        older_than = dt.datetime.now(dt.UTC) - dt.timedelta(days=deps.retention_days)
        async with deps.engine.begin() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            deleted = await calls.delete_expired(conn, restaurant, older_than=older_than)
        return RetentionOut(
            deleted_calls=len(deleted),
            recording_paths=[path for _, path in deleted if path],
            older_than=older_than,
        )

    return router


def demo_router(deps: CoreDeps) -> APIRouter:
    """Invites and passes of the public demo (P14)."""
    refusals: dict[int | str, dict[str, Any]] = {403: {"model": ErrorOut}, 429: {"model": ErrorOut}}
    router = APIRouter(prefix="/demo", tags=["demo"], responses=ERRORS | refusals)
    gateway = [Depends(deps.auth.require("gateway"))]

    # The voice service asks for a pass itself when the call comes by phone (P15).
    @router.post(
        "/passes",
        status_code=201,
        dependencies=[Depends(deps.auth.require("gateway", "voice"))],
    )
    async def issue(body: PassIn) -> PassOut:
        """Exchange an invite code for a pass: one call, to be started within two minutes."""
        async with deps.engine.begin() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            token = await demo.issue_pass(conn, restaurant, deps.demo_limits, code=body.code)
        return PassOut(token=token, expires_in_s=int(demo.PASS_LIFETIME.total_seconds()))

    @router.post(
        "/passes/redeem", status_code=204, dependencies=[Depends(deps.auth.require("voice"))]
    )
    async def redeem(body: RedeemIn) -> Response:
        async with deps.engine.begin() as conn:
            await demo.redeem_pass(conn, token=body.token)
        return Response(status_code=204)

    @router.get("/invites", dependencies=gateway)
    async def list_invites() -> InviteListOut:
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            found = await demo.list_invites(conn, restaurant)
            committed = await demo.committed_today(conn, restaurant, deps.demo_limits)
        return InviteListOut(
            invites=[InviteOut.model_validate(i, from_attributes=True) for i in found],
            committed_paise_today=committed,
            daily_spend_paise=deps.demo_limits.daily_spend_paise,
            paused=demo.is_paused(committed, deps.demo_limits),
        )

    @router.post("/invites", status_code=201, dependencies=gateway)
    async def create_invite(body: InviteIn) -> InviteCreatedOut:
        """The answer holds the code, which cannot be read again later."""
        expires_at = dt.datetime.now(dt.UTC) + dt.timedelta(days=body.days)
        async with deps.engine.begin() as conn:
            invite_id, code = await demo.create_invite(
                conn, label=body.label, calls_per_day=body.calls_per_day, expires_at=expires_at
            )
        return InviteCreatedOut(id=invite_id, code=code)

    @router.delete("/invites/{invite_id}", status_code=204, dependencies=gateway)
    async def revoke_invite(invite_id: UUID) -> Response:
        async with deps.engine.begin() as conn:
            await demo.revoke_invite(conn, invite_id)
        return Response(status_code=204)

    return router


def contact_webhook_router(deps: CoreDeps) -> APIRouter:
    """Guest WhatsApp contacts and provider webhook state updates (P09, I1, I7, I8)."""
    router = APIRouter(tags=["whatsapp-payments"], responses=ERRORS)

    @router.post(
        "/contacts",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(deps.auth.require(*READERS))],
    )
    async def upsert_contact(body: ContactIn) -> ContactOut:
        """Register a guest's consented WhatsApp number (hashed + encrypted at rest)."""
        cipher = _require_cipher(deps)
        async with deps.engine.begin() as conn:
            contact = await contacts.upsert_contact(
                conn, cipher, phone=body.phone, whatsapp_consent=body.whatsapp_consent
            )
        return ContactOut(
            phone_hash=contact.phone_hash,
            masked_phone=contact.masked_phone,
            whatsapp_consent=contact.whatsapp_consent,
        )

    @router.post("/webhooks/whatsapp/inbound", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def inbound_whatsapp(body: InboundWhatsappIn) -> InboundWhatsappOut:
        """Dedupe an inbound WhatsApp message, refresh its 24h window, return latest order."""
        cipher = _require_cipher(deps)
        async with deps.engine.begin() as conn:
            result = await contacts.record_inbound_whatsapp(
                conn,
                cipher,
                event_id=body.event_id,
                phone=body.phone,
                received_at=body.received_at,
            )
        return InboundWhatsappOut(
            duplicate=result.duplicate,
            phone_hash=result.phone_hash,
            masked_phone=result.masked_phone,
            last_inbound_at=result.last_inbound_at,
            latest_order=OrderOut.of(result.latest_order) if result.latest_order else None,
        )

    @router.post("/webhooks/razorpay/payment", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def razorpay_payment(body: PaymentWebhookIn) -> PaymentWebhookOut:
        """Dedupe a Razorpay payment-link webhook and update order payment state once."""
        async with deps.engine.begin() as conn:
            result = await orders.record_payment_webhook(
                conn,
                source=body.source,
                event_id=body.event_id,
                order_number=body.order_number,
                payment_link_id=body.payment_link_id,
                payment_id=body.payment_id,
                amount_paise=body.amount_paise,
                payment_status=body.status,
            )
        return PaymentWebhookOut(
            duplicate=result.duplicate,
            changed=result.changed,
            order=OrderOut.of(result.order) if result.order else None,
        )

    return router


def automation_router(deps: CoreDeps) -> APIRouter:
    """Endpoints for n8n scheduled automations and gateway idempotency (P11)."""
    router = APIRouter(tags=["automations"], responses=ERRORS)
    allowed = ("gateway", "n8n") if "n8n" in deps.auth.callers else ("gateway",)

    @router.get("/reports/daily", dependencies=[Depends(deps.auth.require(*allowed))])
    async def get_daily_report(
        report_date: Annotated[dt.date | None, Query(alias="date")] = None,
    ) -> DailyReportOut:
        """Daily owner digest data (orders, test-mode revenue, calls, top items)."""
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            report = await automations.daily_report(conn, restaurant, report_date=report_date)
        return DailyReportOut(
            business_date=report.business_date,
            orders_count=report.orders_count,
            by_status=report.by_status,
            paid_orders=report.paid_orders,
            cancelled_orders=report.cancelled_orders,
            test_revenue_paise=report.test_revenue_paise,
            gross_orders_paise=report.gross_orders_paise,
            calls_count=report.calls_count,
            calls_by_outcome=report.calls_by_outcome,
            top_items=[
                TopItemOut(name_en=t.name_en, qty=t.qty, revenue_paise=t.revenue_paise)
                for t in report.top_items
            ],
            latency_ms={
                stage: StageLatency.model_validate(v) for stage, v in report.latency_ms.items()
            },
        )

    @router.get("/reports/ops", dependencies=[Depends(deps.auth.require(*allowed))])
    async def get_ops_report() -> OpsReportOut:
        """Recent failures, waiting time and today's spend, and what the owner should be
        told about now. Alerts keep their ``event_id`` for as long as they are one alert."""
        async with deps.engine.connect() as conn:
            restaurant = await menu.get_restaurant(conn, slug=deps.restaurant_slug)
            report = await ops.ops_report(conn, restaurant, deps.alert_limits)
        return OpsReportOut.model_validate(report, from_attributes=True)

    @router.post("/webhooks/n8n/dedupe", dependencies=[Depends(deps.auth.require(*STAFF))])
    async def dedupe_n8n(body: N8nDedupeIn) -> N8nDedupeOut:
        """Deduplicate an n8n notification trigger event_id in processed_webhooks (I8)."""
        async with deps.engine.begin() as conn:
            duplicate = await automations.dedupe_n8n_event(conn, event_id=body.event_id)
        return N8nDedupeOut(duplicate=duplicate)

    return router


def install_routes(app: FastAPI, deps: CoreDeps) -> None:
    install_error_handlers(app)
    app.include_router(menu_router(deps))
    app.include_router(cart_router(deps))
    app.include_router(order_router(deps))
    app.include_router(staff_request_router(deps))
    app.include_router(call_router(deps))
    app.include_router(demo_router(deps))
    app.include_router(contact_webhook_router(deps))
    app.include_router(automation_router(deps))
