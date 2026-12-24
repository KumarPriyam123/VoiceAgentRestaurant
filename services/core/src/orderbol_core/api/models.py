"""Request and response bodies of core's internal API (the OpenAPI schema).

Requests never carry a price, a total or a line's unit price (I2): money only
appears in responses, computed by the engine from the database.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from orderbol_core.domain.pricing import OptionSpec, PricedLine, Totals
from orderbol_core.schema import LINE_QTY_MAX, NOTE_MAX_CHARS
from orderbol_core.search.constraints import Filters
from orderbol_core.search.service import Candidate, Hit, Reason, Resolution, SearchResult
from orderbol_core.store.carts import CartView, Readback
from orderbol_core.store.menu import MenuCategory, MenuItem, Restaurant
from orderbol_core.store.orders import OrderView

Qty = Annotated[int, Field(ge=1, le=LINE_QTY_MAX)]
Version = Annotated[int, Field(ge=1)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- errors ----------


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorOut(BaseModel):
    error: ErrorDetail


# ---------- menu ----------


class OptionOut(BaseModel):
    id: UUID
    slug: str
    name_en: str
    name_hi: str
    price_delta_paise: int
    is_default: bool


class OptionGroupOut(BaseModel):
    id: UUID
    key: str
    name_en: str
    name_hi: str
    min_select: int
    max_select: int
    options: list[OptionOut]


class MenuItemOut(BaseModel):
    id: UUID
    slug: str
    category_id: UUID
    name_en: str
    name_hi: str
    aliases: list[str]
    description: str
    price_paise: int
    is_veg: bool
    is_jain: bool
    spice_level: int
    allergens_listed: list[str] = Field(
        description="Allergens the menu data lists. Not a safety claim (I5)."
    )
    available: bool
    option_groups: list[OptionGroupOut]

    @classmethod
    def of(cls, item: MenuItem) -> MenuItemOut:
        spec = item.spec
        return cls(
            id=spec.id,
            slug=spec.slug,
            category_id=item.category_id,
            name_en=spec.name_en,
            name_hi=spec.name_hi,
            aliases=list(item.aliases),
            description=item.description,
            price_paise=spec.price_paise,
            is_veg=item.is_veg,
            is_jain=item.is_jain,
            spice_level=item.spice_level,
            allergens_listed=list(item.allergens_listed),
            available=spec.available,
            option_groups=[
                OptionGroupOut(
                    id=g.id,
                    key=g.key,
                    name_en=g.name_en,
                    name_hi=g.name_hi,
                    min_select=g.min_select,
                    max_select=g.max_select,
                    options=[
                        OptionOut(
                            id=o.id,
                            slug=o.slug,
                            name_en=o.name_en,
                            name_hi=o.name_hi,
                            price_delta_paise=o.price_delta_paise,
                            is_default=o.is_default,
                        )
                        for o in g.options
                    ],
                )
                for g in spec.groups
            ],
        )


class CategoryOut(BaseModel):
    id: UUID
    slug: str
    name_en: str
    name_hi: str
    items: list[MenuItemOut]


class RestaurantOut(BaseModel):
    slug: str
    name: str
    currency: Literal["INR"] = "INR"
    tax_rate_bps: int
    packaging_fee_paise: int = Field(description="Charged once per takeaway order.")

    @classmethod
    def of(cls, r: Restaurant) -> RestaurantOut:
        return cls(
            slug=r.slug,
            name=r.name,
            tax_rate_bps=r.tax_rate_bps,
            packaging_fee_paise=r.packaging_fee_paise,
        )


class MenuOut(BaseModel):
    restaurant: RestaurantOut
    categories: list[CategoryOut]

    @classmethod
    def of(cls, r: Restaurant, categories: tuple[MenuCategory, ...]) -> MenuOut:
        return cls(
            restaurant=RestaurantOut.of(r),
            categories=[
                CategoryOut(
                    id=c.id,
                    slug=c.slug,
                    name_en=c.name_en,
                    name_hi=c.name_hi,
                    items=[MenuItemOut.of(i) for i in c.items],
                )
                for c in categories
            ],
        )


# ---------- menu search (P03) ----------

# The seed's allergen vocabulary (a test keeps the two in step).
Allergen = Literal[
    "dairy", "egg", "fish", "gluten", "mustard", "nuts", "peanuts", "sesame", "shellfish", "soy"
]
CategorySlug = Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=60)]


class FiltersIn(_In):
    """Hard filters, applied in SQL before ranking. The guest's words can add
    more ("bina pyaaz-lehsun", "not too spicy", "nuts se allergy"); the stricter
    of the two always applies."""

    veg: bool | None = Field(None, description="true: veg only; false: non-veg only")
    jain_only: bool = False
    max_spice: Annotated[int, Field(ge=0, le=3)] | None = None
    categories: Annotated[list[CategorySlug], Field(min_length=1, max_length=8)] | None = None
    exclude_allergens: Annotated[list[Allergen], Field(max_length=10)] = Field(
        default_factory=list,
        description="Drop dishes whose menu entry lists any of these. Not a safety claim (I5).",
    )

    def to_filters(self) -> Filters:
        return Filters(
            veg=self.veg,
            jain_only=self.jain_only,
            max_spice=self.max_spice,
            categories=tuple(self.categories) if self.categories is not None else None,
            exclude_allergens=tuple(sorted(set(self.exclude_allergens))),
        )


class FiltersOut(BaseModel):
    veg: bool | None
    jain_only: bool
    max_spice: int | None
    categories: list[str] | None
    exclude_allergens: list[str]
    available_only: bool
    contradictory: bool = Field(description="The constraints exclude every dish (veg and non-veg)")

    @classmethod
    def of(cls, f: Filters) -> FiltersOut:
        return cls(
            veg=f.veg,
            jain_only=f.jain_only,
            max_spice=f.max_spice,
            categories=list(f.categories) if f.categories is not None else None,
            exclude_allergens=list(f.exclude_allergens),
            available_only=f.available_only,
            contradictory=f.contradictory,
        )


class SearchIn(_In):
    query: Annotated[str, Field(min_length=1, max_length=300)]
    filters: FiltersIn = Field(default_factory=FiltersIn)
    limit: Annotated[int, Field(ge=1, le=20)] = 5
    mode: Literal["hybrid", "lexical", "vector"] = "hybrid"


class ReasonOut(BaseModel):
    kind: Literal["name", "alias", "tag", "text", "semantic", "filter"] = Field(
        description="name/alias/tag: trigram match on that menu term; text: menu words "
        "shared with the query; semantic: embedding similarity; filter: no dish words, "
        "listed because it passes the filters"
    )
    matched: str | None
    score: float

    @classmethod
    def of(cls, r: Reason) -> ReasonOut:
        return cls(kind=r.kind, matched=r.matched, score=r.score)


class ConstraintOut(BaseModel):
    kind: str
    value: str
    phrase: str = Field(description="The guest's words that set it (folded Roman form)")


class SearchHitOut(BaseModel):
    item_id: UUID
    slug: str
    name_en: str
    name_hi: str
    category: str
    price_paise: int
    is_veg: bool
    is_jain: bool
    spice_level: int
    allergens_listed: list[str]
    available: bool
    score: float
    reasons: list[ReasonOut]

    @classmethod
    def of(cls, h: Hit | Candidate, score: float) -> SearchHitOut:
        r = h.item
        return cls(
            item_id=r.id,
            slug=r.slug,
            name_en=r.name_en,
            name_hi=r.name_hi,
            category=r.category,
            price_paise=r.price_paise,
            is_veg=r.is_veg,
            is_jain=r.is_jain,
            spice_level=r.spice_level,
            allergens_listed=list(r.allergens_listed),
            available=r.available,
            score=score,
            reasons=[ReasonOut.of(x) for x in h.reasons],
        )


class SearchOut(BaseModel):
    mode: Literal["hybrid", "lexical", "vector"]
    filters: FiltersOut = Field(description="Filters applied: the caller's plus the guest's words")
    constraints: list[ConstraintOut] = Field(description="Constraints read from the query")
    notices: list[str] = Field(description="Say these to the guest (e.g. the allergen caveat)")
    notes: list[str]
    hits: list[SearchHitOut]

    @classmethod
    def of(cls, r: SearchResult) -> SearchOut:
        return cls(
            mode=r.mode.value,
            filters=FiltersOut.of(r.filters),
            constraints=[
                ConstraintOut(kind=c.kind, value=c.value, phrase=c.phrase) for c in r.constraints
            ],
            notices=list(r.notices),
            notes=list(r.notes),
            hits=[SearchHitOut.of(h, h.score) for h in r.hits],
        )


class ResolveIn(_In):
    text: Annotated[str, Field(min_length=1, max_length=200)]
    limit: Annotated[int, Field(ge=1, le=5)] = 3


class ResolveOut(BaseModel):
    status: Literal["matched", "ambiguous", "no_match"] = Field(
        description="matched: one dish, confidently; ambiguous: ask the guest which "
        "candidate; no_match: candidates are suggestions only"
    )
    mode: Literal["hybrid", "lexical"]
    candidates: list[SearchHitOut] = Field(
        description="Best first; score is the confidence (0-1). Sold-out dishes are "
        "included with available=false so the guest can be told."
    )
    notes: list[str]

    @classmethod
    def of(cls, r: Resolution) -> ResolveOut:
        return cls(
            status=r.status.value,
            mode=r.mode.value,
            candidates=[SearchHitOut.of(c, c.confidence) for c in r.candidates],
            notes=list(r.notes),
        )


class AvailabilityIn(_In):
    available: bool


# ---------- carts ----------


class CreateCartIn(_In):
    channel: Literal["dine_in", "takeaway"]
    table_number: Annotated[int, Field(ge=1, le=999)] | None = None
    phone_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = Field(
        default=None, description="SHA-256 hex of the guest's phone number; never the number."
    )

    @model_validator(mode="after")
    def _table_iff_dine_in(self) -> CreateCartIn:
        if (self.channel == "dine_in") != (self.table_number is not None):
            raise ValueError("table_number is required for dine_in and not allowed for takeaway")
        return self


class AddLineIn(_In):
    item_id: UUID
    qty: Qty = 1
    option_ids: Annotated[list[UUID], Field(max_length=10)] = Field(default_factory=list)
    expected_version: Version | None = None


class UpdateLineIn(_In):
    qty: Qty
    expected_version: Version | None = None


class SetNoteIn(_In):
    note: Annotated[str, Field(max_length=NOTE_MAX_CHARS)] | None = Field(
        default=None,
        description="Stored verbatim as data for the kitchen. Empty or null clears it.",
    )
    expected_version: Version | None = None

    @field_validator("note")
    @classmethod
    def _no_control_chars(cls, value: str | None) -> str | None:
        if value is not None and any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("note must not contain control characters")
        return value


class ConfirmationIn(_In):
    expected_version: Version | None = None


class LineOptionOut(BaseModel):
    option_id: UUID
    group_key: str
    slug: str
    name_en: str
    name_hi: str
    price_delta_paise: int

    @classmethod
    def of(cls, o: OptionSpec) -> LineOptionOut:
        return cls(
            option_id=o.id,
            group_key=o.group_key,
            slug=o.slug,
            name_en=o.name_en,
            name_hi=o.name_hi,
            price_delta_paise=o.price_delta_paise,
        )


class CartLineOut(BaseModel):
    id: UUID
    item_id: UUID
    name_en: str
    name_hi: str
    qty: int
    options: list[LineOptionOut]
    unit_price_paise: int
    line_total_paise: int
    available: bool

    @classmethod
    def of(cls, line: PricedLine) -> CartLineOut:
        return cls(
            id=line.line_id,
            item_id=line.item.id,
            name_en=line.item.name_en,
            name_hi=line.item.name_hi,
            qty=line.qty,
            options=[LineOptionOut.of(o) for o in line.options],
            unit_price_paise=line.unit_price_paise,
            line_total_paise=line.line_total_paise,
            available=line.item.available,
        )


class TotalsOut(BaseModel):
    subtotal_paise: int
    packaging_paise: int
    tax_paise: int
    tax_rate_bps: int
    total_paise: int

    @classmethod
    def of(cls, t: Totals) -> TotalsOut:
        return cls(
            subtotal_paise=t.subtotal_paise,
            packaging_paise=t.packaging_paise,
            tax_paise=t.tax_paise,
            tax_rate_bps=t.tax_rate_bps,
            total_paise=t.total_paise,
        )


class CartOut(BaseModel):
    id: UUID
    channel: str
    table_number: int | None
    status: str
    version: int
    note: str | None
    lines: list[CartLineOut]
    totals: TotalsOut

    @classmethod
    def of(cls, c: CartView) -> CartOut:
        return cls(
            id=c.id,
            channel=c.channel,
            table_number=c.table_number,
            status=c.status,
            version=c.version,
            note=c.note,
            lines=[CartLineOut.of(line) for line in c.lines],
            totals=TotalsOut.of(c.totals),
        )


class ReadbackOut(BaseModel):
    cart: CartOut
    text_en: str
    text_hi: str
    text_hinglish: str
    confirmation_token: str = Field(
        description="Pass to POST /orders with cart.version once the guest says yes."
    )
    expires_at: datetime

    @classmethod
    def of(cls, r: Readback) -> ReadbackOut:
        return cls(
            cart=CartOut.of(r.cart),
            text_en=r.text_en,
            text_hi=r.text_hi,
            text_hinglish=r.text_hinglish,
            confirmation_token=r.confirmation_token,
            expires_at=datetime.fromtimestamp(r.expires_at, tz=UTC),
        )


# ---------- orders ----------


class PlaceOrderIn(_In):
    cart_id: UUID
    cart_version: Version
    confirmation_token: Annotated[str, Field(min_length=1, max_length=512)]
    idempotency_key: Annotated[
        str, Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    ]


class OrderLineOut(BaseModel):
    item_id: UUID
    name_en: str
    name_hi: str
    qty: int
    unit_price_paise: int
    options: list[LineOptionOut]
    line_total_paise: int


class OrderOut(BaseModel):
    id: UUID
    cart_id: UUID
    number: str
    status: str
    payment_status: str
    channel: str
    table_number: int | None
    note: str | None
    lines: list[OrderLineOut]
    totals: TotalsOut
    version: int
    created_at: datetime

    @classmethod
    def of(cls, o: OrderView) -> OrderOut:
        return cls(
            id=o.id,
            cart_id=o.cart_id,
            number=o.number,
            status=o.status,
            payment_status=o.payment_status,
            channel=o.channel,
            table_number=o.table_number,
            note=o.note,
            lines=[
                OrderLineOut(
                    item_id=line.item_id,
                    name_en=line.name_en,
                    name_hi=line.name_hi,
                    qty=line.qty,
                    unit_price_paise=line.unit_price_paise,
                    options=[LineOptionOut.model_validate(opt) for opt in line.options],
                    line_total_paise=line.line_total_paise,
                )
                for line in o.lines
            ],
            totals=TotalsOut.of(o.totals),
            version=o.version,
            created_at=o.created_at,
        )


class TransitionIn(_In):
    to: Literal["placed", "accepted", "preparing", "ready", "completed", "cancelled"]
    expected_version: Version


class StaffOrderOut(OrderOut):
    """Order representation for staff console / kitchen board (keeps MCP OrderOut unchanged)."""

    updated_at: datetime

    @classmethod
    def of_staff(cls, o: OrderView) -> StaffOrderOut:
        base = OrderOut.of(o)
        return cls(**base.model_dump(), updated_at=o.updated_at)


class OrderListOut(BaseModel):
    orders: list[StaffOrderOut]
    server_time: datetime


class OutboxEventOut(BaseModel):
    event_id: int
    aggregate_type: str
    aggregate_id: UUID
    event_type: str
    payload: dict[str, Any]
    created_at: datetime


class OutboxEventListOut(BaseModel):
    events: list[OutboxEventOut]
    latest_event_id: int


class DashboardSummaryOut(BaseModel):
    business_date: date
    orders_today: int
    by_status: dict[str, int]
    paid_orders_today: int
    test_revenue_paise_today: int
    gross_orders_paise_today: int
    calls_today: int
    latency_ms: dict[str, StageLatency]


# ---------- policies ----------


class PolicyOut(BaseModel):
    key: Literal["allergens"]
    version: str = Field(description="Hash of the text; changes whenever the text does")
    text: str = Field(description="Markdown")


# ---------- staff requests ----------

HandoffReason = Literal[
    "allergy", "guest_asked", "complaint", "large_order", "agent_stuck", "other"
]


class StaffRequestIn(_In):
    reason: HandoffReason
    channel: Literal["dine_in", "takeaway"]
    table_number: Annotated[int, Field(ge=1, le=999)] | None = None
    cart_id: UUID | None = None
    conversation_ref: Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")] | None = Field(
        None, description="Opaque id of the chat or call, for staff to find the transcript"
    )


class StaffRequestOut(BaseModel):
    request_id: UUID
    status: Literal["open"]


# ---------- calls (P06) ----------

CallOutcome = Literal["placed", "no_order", "handoff", "hangup", "error", "timeout"]
MarkName = Literal[
    "speech_end", "stt_final", "llm_first_text", "tts_first_audio", "first_audio_played"
]
TEXT_MAX = 4000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CallIn(_Strict):
    pipeline: Literal["A", "B", "C"]
    channel: Literal["dine_in", "takeaway"]
    table_number: int | None = Field(None, ge=1, le=999)
    # the written script a test call follows (evals/voice); never set for guests
    script_id: str | None = Field(None, pattern=r"^[A-Za-z0-9-]{1,40}$")
    line: Literal["browser", "phone"] = "browser"


class CallCreated(BaseModel):
    call_id: UUID


class CallTurnIn(_Strict):
    role: Literal["guest", "assistant", "system"]
    text: str = Field(max_length=TEXT_MAX)
    started_at: datetime | None = None
    ended_at: datetime | None = None


class CallTurnOut(BaseModel):
    seq: int


class CallMarksIn(_Strict):
    turn: int = Field(ge=1, le=10_000)
    marks: dict[MarkName, Annotated[float, Field(ge=0, le=24 * 3600 * 1000)]]
    truncated: bool = False


class CallUsageLine(_Strict):
    """One thing a call used. ``inr`` is empty when its price is not known."""

    item: Annotated[str, Field(pattern=r"^[a-z_]{1,40}$")]
    engine: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]
    quantity: Annotated[float, Field(ge=0)]
    unit: Literal["tokens", "seconds", "characters"]
    inr: Annotated[float, Field(ge=0)] | None


class CallUsage(_Strict):
    """What ``cost_estimate_paise`` was worked out from (P12)."""

    prices_as_of: date
    usd_inr: Annotated[float, Field(gt=0)]
    lines: Annotated[list[CallUsageLine], Field(max_length=40)]


class CallEndIn(_Strict):
    outcome: CallOutcome
    cart_id: UUID | None = None
    # relative to the voice service's recordings folder; never an absolute path
    recording_path: str | None = Field(
        None, pattern=r"^[A-Za-z0-9._-]{1,64}(/[A-Za-z0-9._-]{1,64}){0,2}$"
    )
    cost_estimate_paise: int | None = Field(None, ge=0)
    usage: CallUsage | None = None


class InviteIn(_Strict):
    label: Annotated[str, Field(min_length=1, max_length=80)]
    calls_per_day: Annotated[int, Field(ge=1, le=100)] = 5
    days: Annotated[int, Field(ge=1, le=90)] = 14


class InviteCreatedOut(BaseModel):
    id: UUID
    code: str


class InviteOut(BaseModel):
    id: UUID
    label: str
    calls_per_day: int
    calls_today: int
    expires_at: datetime
    revoked: bool


class InviteListOut(BaseModel):
    invites: list[InviteOut]
    committed_paise_today: int
    daily_spend_paise: int
    paused: bool


class PassIn(_Strict):
    code: Annotated[str, Field(min_length=4, max_length=40)]


class PassOut(BaseModel):
    token: str
    expires_in_s: int


class RedeemIn(_Strict):
    token: Annotated[str, Field(min_length=20, max_length=100)]


class CallSummaryIn(_Strict):
    summary: Annotated[str, Field(min_length=1, max_length=600)]
    usage: CallUsage
    cost_estimate_paise: int | None = Field(None, ge=0)


class CallSummaryOut(BaseModel):
    id: UUID
    pipeline: str
    channel: str
    table_number: int | None
    started_at: datetime
    ended_at: datetime | None
    consent_played: bool
    outcome: str | None
    cart_id: UUID | None
    recording_path: str | None
    turns: int
    latency_marks: list[dict[str, Any]]
    cost_estimate_paise: int | None
    script_id: str | None
    line: str
    flagged_for_review: bool = False
    review_note: str | None = None
    flagged_at: datetime | None = None


class CallFlagIn(_Strict):
    flagged: bool
    note: Annotated[str, Field(max_length=500)] | None = None

    @field_validator("note")
    @classmethod
    def _no_control_chars(cls, value: str | None) -> str | None:
        if value is not None and any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("review note must not contain control characters")
        return value


class CallDetailOut(CallSummaryOut):
    going_on: bool
    usage: CallUsage | None = None
    summary: str | None = None
    transcript: list[dict[str, Any]]


class StageLatency(BaseModel):
    n: int
    p50: float | None
    p95: float | None


class CallLogOut(BaseModel):
    calls: list[CallSummaryOut]
    latency_ms: dict[str, StageLatency]


class RetentionOut(BaseModel):
    deleted_calls: int
    recording_paths: list[str]
    older_than: datetime


# ---------- contacts, WhatsApp & payments (P09) ----------


class ContactIn(_In):
    phone: Annotated[str, Field(min_length=10, max_length=24)]
    whatsapp_consent: bool


class ContactOut(BaseModel):
    phone_hash: str
    masked_phone: str
    whatsapp_consent: bool


class CartContactOut(BaseModel):
    cart: CartOut
    contact: ContactOut


class OrderContactOut(BaseModel):
    order: OrderOut
    contact: ContactOut


class WhatsappTargetOut(BaseModel):
    order: OrderOut
    consented: bool
    phone: str | None
    last_inbound_at: datetime | None
    payment_link_id: str | None
    payment_link_url: str | None
    payment_link_expires_at: datetime | None
    placed_notified_at: datetime | None
    paid_notified_at: datetime | None


class PaymentLinkIn(_In):
    payment_link_id: Annotated[str, Field(min_length=1, max_length=128)]
    payment_link_url: Annotated[str, Field(min_length=1, max_length=512)]
    expires_at: datetime | None = None


class PaymentLinkOut(BaseModel):
    order_id: UUID
    payment_link_id: str
    payment_link_url: str
    expires_at: datetime | None
    created: bool


class NotificationIn(_In):
    kind: Literal["placed", "paid"]


class NotificationOut(BaseModel):
    order_id: UUID
    kind: Literal["placed", "paid"]
    newly_marked: bool


class InboundWhatsappIn(_In):
    event_id: Annotated[str, Field(min_length=1, max_length=256)]
    phone: Annotated[str, Field(min_length=10, max_length=24)]
    received_at: datetime


class InboundWhatsappOut(BaseModel):
    duplicate: bool
    phone_hash: str | None
    masked_phone: str | None
    last_inbound_at: datetime | None
    latest_order: OrderOut | None


class PaymentWebhookIn(_In):
    source: Literal["razorpay"] = "razorpay"
    event_id: Annotated[str, Field(min_length=1, max_length=256)]
    order_number: Annotated[str, Field(min_length=3, max_length=64)]
    payment_link_id: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    payment_id: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    amount_paise: Annotated[int, Field(ge=0)] | None = None
    status: Literal["paid", "failed"]


class PaymentWebhookOut(BaseModel):
    duplicate: bool
    changed: bool
    order: OrderOut | None


# ---------- n8n automations (P11) ----------


class TopItemOut(BaseModel):
    name_en: str
    qty: int
    revenue_paise: int


class DailyReportOut(BaseModel):
    business_date: date
    orders_count: int
    by_status: dict[str, int]
    paid_orders: int
    cancelled_orders: int
    test_revenue_paise: int
    gross_orders_paise: int
    calls_count: int
    calls_by_outcome: dict[str, int]
    top_items: list[TopItemOut]
    latency_ms: dict[str, StageLatency]


class OpsAlertOut(BaseModel):
    code: str
    event_id: str
    text: str


class OpsReportOut(BaseModel):
    window_minutes: int
    calls: int
    failed_calls: int
    turns: int
    voice_p95_ms: float | None
    spend_today_paise: int
    unpriced_calls_today: int
    alerts: list[OpsAlertOut]


class N8nDedupeIn(_In):
    event_id: Annotated[str, Field(min_length=1, max_length=256)]


class N8nDedupeOut(BaseModel):
    duplicate: bool
