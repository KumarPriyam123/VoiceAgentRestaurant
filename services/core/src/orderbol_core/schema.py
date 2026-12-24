"""Database schema for core (schema ``app``). Core is the only writer (I1).

SQLAlchemy Core tables: queries stay explicit (row locks, ON CONFLICT), and the
domain layer works on plain dataclasses rather than ORM objects. Alembic
migrations must match this metadata; a test compares them.

Money columns are integer paise (I2). CHECK constraints repeat the engine's
rules so a bug in Python cannot store an impossible order.
"""

from __future__ import annotations

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    Date,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP, TSVECTOR, UUID

SCHEMA = "app"

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

metadata = MetaData(schema=SCHEMA, naming_convention=NAMING_CONVENTION)

CHANNELS = ("dine_in", "takeaway")
CART_STATUSES = ("open", "ordered", "abandoned")
ORDER_STATUSES = ("placed", "accepted", "preparing", "ready", "completed", "cancelled")
PAYMENT_STATUSES = ("pending", "paid", "failed")
PIPELINES = ("A", "B", "C")
CALL_LINES = ("browser", "phone")
TURN_ROLES = ("guest", "assistant", "system")
NOTE_MAX_CHARS = 140
LINE_QTY_MAX = 20
# Menu search (P03). The vector column's size is the embedding size every
# configured model must produce (the OpenAI model is asked for this many).
EMBEDDING_DIM = 384
SEARCH_TERM_KINDS = ("name", "alias", "tag")


def _in(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


def _uuid_pk() -> Column[object]:
    return Column("id", UUID(as_uuid=True), primary_key=True)


def _created() -> Column[object]:
    return Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


def _updated() -> Column[object]:
    return Column("updated_at", TIMESTAMP(timezone=True), nullable=False, server_default=func.now())


restaurants = Table(
    "restaurants",
    metadata,
    _uuid_pk(),
    Column("slug", Text, nullable=False, unique=True),
    Column("name", Text, nullable=False),
    Column("timezone", Text, nullable=False),
    Column("order_prefix", Text, nullable=False),
    Column("tax_rate_bps", Integer, nullable=False),
    Column("packaging_fee_paise", Integer, nullable=False),
    _created(),
    CheckConstraint("tax_rate_bps BETWEEN 0 AND 10000", name="tax_rate_range"),
    CheckConstraint("packaging_fee_paise >= 0", name="packaging_non_negative"),
    CheckConstraint("order_prefix ~ '^[A-Z]{2,4}$'", name="order_prefix_format"),
)

tables = Table(
    "tables",
    metadata,
    _uuid_pk(),
    Column("restaurant_id", UUID(as_uuid=True), ForeignKey("restaurants.id"), nullable=False),
    Column("number", Integer, nullable=False),
    Column("label", Text, nullable=False),
    UniqueConstraint("restaurant_id", "number"),
    CheckConstraint("number > 0", name="number_positive"),
)

menu_categories = Table(
    "menu_categories",
    metadata,
    _uuid_pk(),
    Column("restaurant_id", UUID(as_uuid=True), ForeignKey("restaurants.id"), nullable=False),
    Column("slug", Text, nullable=False),
    Column("name_en", Text, nullable=False),
    Column("name_hi", Text, nullable=False),
    Column("sort_order", Integer, nullable=False),
    # Words guests use for the category ("starter", "meetha"); search tags (P03).
    Column("tags", ARRAY(Text), nullable=False, server_default=text("'{}'")),
    UniqueConstraint("restaurant_id", "slug"),
)

menu_items = Table(
    "menu_items",
    metadata,
    _uuid_pk(),
    Column("restaurant_id", UUID(as_uuid=True), ForeignKey("restaurants.id"), nullable=False),
    Column("category_id", UUID(as_uuid=True), ForeignKey("menu_categories.id"), nullable=False),
    Column("slug", Text, nullable=False),
    Column("name_en", Text, nullable=False),
    Column("name_hi", Text, nullable=False),
    Column("aliases", ARRAY(Text), nullable=False, server_default=text("'{}'")),
    Column("description", Text, nullable=False),
    Column("price_paise", Integer, nullable=False),
    Column("is_veg", Boolean, nullable=False),
    Column("is_jain", Boolean, nullable=False),
    Column("spice_level", SmallInteger, nullable=False),
    Column("allergens_listed", ARRAY(Text), nullable=False, server_default=text("'{}'")),
    Column("available", Boolean, nullable=False, server_default=text("true")),
    Column("sort_order", Integer, nullable=False),
    # Menu search (P03), maintained by core from the columns above:
    # folded Roman words of names, aliases, description and tags, for full text;
    Column("search_text", Text, nullable=False, server_default=text("''")),
    Column(
        "search_tsv",
        TSVECTOR,
        Computed("to_tsvector('simple'::regconfig, search_text)", persisted=True),
    ),
    # hash of the text an embedding is made from (current menu data) ...
    Column("doc_hash", Text, nullable=True),
    # ... and the embedding, its model, and the hash of the text it was made from.
    # A row is used for vector search only while embedding_doc_hash = doc_hash.
    Column("embedding", VECTOR(EMBEDDING_DIM), nullable=True),
    Column("embedding_model", Text, nullable=True),
    Column("embedding_doc_hash", Text, nullable=True),
    _created(),
    _updated(),
    UniqueConstraint("restaurant_id", "slug"),
    CheckConstraint("price_paise >= 0", name="price_non_negative"),
    CheckConstraint("spice_level BETWEEN 0 AND 3", name="spice_range"),
    CheckConstraint("NOT is_jain OR is_veg", name="jain_implies_veg"),
)
Index("ix_menu_items_category_id", menu_items.c.category_id)
Index("ix_menu_items_search_tsv", menu_items.c.search_tsv, postgresql_using="gin")
Index(
    "ix_menu_items_embedding",
    menu_items.c.embedding,
    postgresql_using="hnsw",
    postgresql_with={"m": 16, "ef_construction": 64},
    postgresql_ops={"embedding": "vector_cosine_ops"},
)

# One row per searchable name, alias or tag of an item, in folded Roman form
# (``orderbol_core.search.hinglish``), for trigram matching. Rebuilt by core
# whenever the menu is seeded.
menu_search_terms = Table(
    "menu_search_terms",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column(
        "item_id",
        UUID(as_uuid=True),
        ForeignKey("menu_items.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("kind", Text, nullable=False),
    Column("term", Text, nullable=False),
    Column("folded", Text, nullable=False),
    UniqueConstraint("item_id", "kind", "folded"),
    CheckConstraint(_in("kind", SEARCH_TERM_KINDS), name="kind"),
    CheckConstraint("folded <> ''", name="folded_not_empty"),
)

option_groups = Table(
    "option_groups",
    metadata,
    _uuid_pk(),
    Column(
        "item_id",
        UUID(as_uuid=True),
        ForeignKey("menu_items.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("key", Text, nullable=False),
    Column("name_en", Text, nullable=False),
    Column("name_hi", Text, nullable=False),
    Column("min_select", SmallInteger, nullable=False),
    Column("max_select", SmallInteger, nullable=False),
    Column("sort_order", Integer, nullable=False),
    UniqueConstraint("item_id", "key"),
    CheckConstraint(
        "min_select >= 0 AND max_select >= 1 AND min_select <= max_select", name="range"
    ),
)

item_options = Table(
    "item_options",
    metadata,
    _uuid_pk(),
    Column(
        "group_id",
        UUID(as_uuid=True),
        ForeignKey("option_groups.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "item_id",
        UUID(as_uuid=True),
        ForeignKey("menu_items.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("slug", Text, nullable=False),
    Column("name_en", Text, nullable=False),
    Column("name_hi", Text, nullable=False),
    Column("price_delta_paise", Integer, nullable=False),
    Column("is_default", Boolean, nullable=False, server_default=text("false")),
    Column("sort_order", Integer, nullable=False),
    UniqueConstraint("group_id", "slug"),
)
Index("ix_item_options_item_id", item_options.c.item_id)

carts = Table(
    "carts",
    metadata,
    _uuid_pk(),
    Column("restaurant_id", UUID(as_uuid=True), ForeignKey("restaurants.id"), nullable=False),
    Column("channel", Text, nullable=False),
    Column("table_id", UUID(as_uuid=True), ForeignKey("tables.id"), nullable=True),
    Column("phone_hash", Text, nullable=True),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("status", Text, nullable=False, server_default=text("'open'")),
    Column("note", Text, nullable=True),
    _created(),
    _updated(),
    CheckConstraint(_in("channel", CHANNELS), name="channel"),
    CheckConstraint(_in("status", CART_STATUSES), name="status"),
    CheckConstraint("(channel = 'dine_in') = (table_id IS NOT NULL)", name="table_iff_dine_in"),
    CheckConstraint(f"note IS NULL OR char_length(note) <= {NOTE_MAX_CHARS}", name="note_length"),
    CheckConstraint("version >= 1", name="version_positive"),
)

cart_lines = Table(
    "cart_lines",
    metadata,
    _uuid_pk(),
    Column(
        "cart_id", UUID(as_uuid=True), ForeignKey("carts.id", ondelete="CASCADE"), nullable=False
    ),
    Column("item_id", UUID(as_uuid=True), ForeignKey("menu_items.id"), nullable=False),
    Column("qty", Integer, nullable=False),
    Column("option_ids", ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'")),
    Column("position", Integer, nullable=False),
    _created(),
    CheckConstraint(f"qty BETWEEN 1 AND {LINE_QTY_MAX}", name="qty_range"),
)
Index("ix_cart_lines_cart_id", cart_lines.c.cart_id)

orders = Table(
    "orders",
    metadata,
    _uuid_pk(),
    Column("restaurant_id", UUID(as_uuid=True), ForeignKey("restaurants.id"), nullable=False),
    Column("cart_id", UUID(as_uuid=True), ForeignKey("carts.id"), nullable=False, unique=True),
    Column("number", Text, nullable=False, unique=True),
    Column("business_date", Date, nullable=False),
    Column("daily_seq", Integer, nullable=False),
    Column("status", Text, nullable=False, server_default=text("'placed'")),
    Column("payment_status", Text, nullable=False, server_default=text("'pending'")),
    Column("channel", Text, nullable=False),
    Column("table_id", UUID(as_uuid=True), ForeignKey("tables.id"), nullable=True),
    Column("phone_hash", Text, nullable=True),
    Column("subtotal_paise", Integer, nullable=False),
    Column("tax_paise", Integer, nullable=False),
    Column("packaging_paise", Integer, nullable=False),
    Column("total_paise", Integer, nullable=False),
    Column("tax_rate_bps", Integer, nullable=False),
    Column("note", Text, nullable=True),
    Column("payment_link_id", Text, nullable=True),
    Column("payment_link_url", Text, nullable=True),
    Column("payment_link_expires_at", TIMESTAMP(timezone=True), nullable=True),
    Column("payment_id", Text, nullable=True),
    Column("paid_at", TIMESTAMP(timezone=True), nullable=True),
    Column("placed_notified_at", TIMESTAMP(timezone=True), nullable=True),
    Column("paid_notified_at", TIMESTAMP(timezone=True), nullable=True),
    Column("idempotency_key", Text, nullable=False, unique=True),
    Column("version", Integer, nullable=False, server_default=text("1")),
    _created(),
    _updated(),
    UniqueConstraint("restaurant_id", "business_date", "daily_seq"),
    CheckConstraint(_in("status", ORDER_STATUSES), name="status"),
    CheckConstraint(_in("payment_status", PAYMENT_STATUSES), name="payment_status"),
    CheckConstraint(_in("channel", CHANNELS), name="channel"),
    CheckConstraint(
        "subtotal_paise >= 0 AND tax_paise >= 0 AND packaging_paise >= 0", name="money_non_negative"
    ),
    CheckConstraint("total_paise = subtotal_paise + tax_paise + packaging_paise", name="total_sum"),
    CheckConstraint(
        "char_length(idempotency_key) BETWEEN 8 AND 128", name="idempotency_key_length"
    ),
    CheckConstraint("version >= 1", name="version_positive"),
)
Index("ix_orders_phone_hash", orders.c.phone_hash)
Index("ix_orders_business_date", orders.c.restaurant_id, orders.c.business_date)
Index("ix_orders_updated_at", orders.c.restaurant_id, orders.c.updated_at)

order_lines = Table(
    "order_lines",
    metadata,
    _uuid_pk(),
    Column(
        "order_id", UUID(as_uuid=True), ForeignKey("orders.id", ondelete="CASCADE"), nullable=False
    ),
    Column("item_id", UUID(as_uuid=True), ForeignKey("menu_items.id"), nullable=False),
    Column("position", Integer, nullable=False),
    Column("name_en", Text, nullable=False),
    Column("name_hi", Text, nullable=False),
    Column("qty", Integer, nullable=False),
    Column("unit_price_paise", Integer, nullable=False),
    Column("options", JSONB, nullable=False),
    Column("line_total_paise", Integer, nullable=False),
    CheckConstraint(f"qty BETWEEN 1 AND {LINE_QTY_MAX}", name="qty_range"),
    CheckConstraint("unit_price_paise >= 0", name="unit_price_non_negative"),
    CheckConstraint("line_total_paise = unit_price_paise * qty", name="line_total"),
)
Index("ix_order_lines_order_id", order_lines.c.order_id)

order_counters = Table(
    "order_counters",
    metadata,
    Column(
        "restaurant_id",
        UUID(as_uuid=True),
        ForeignKey("restaurants.id"),
        primary_key=True,
    ),
    Column("business_date", Date, primary_key=True),
    Column("last_seq", Integer, nullable=False),
)

calls = Table(
    "calls",
    metadata,
    _uuid_pk(),
    Column("restaurant_id", UUID(as_uuid=True), ForeignKey("restaurants.id"), nullable=False),
    Column("pipeline", Text, nullable=False),
    Column("channel", Text, nullable=False),
    Column("table_id", UUID(as_uuid=True), ForeignKey("tables.id"), nullable=True),
    Column("cart_id", UUID(as_uuid=True), ForeignKey("carts.id"), nullable=True),
    Column("started_at", TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    Column("ended_at", TIMESTAMP(timezone=True), nullable=True),
    Column("consent_played", Boolean, nullable=False, server_default=text("false")),
    Column("latency_marks", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("cost_estimate_paise", Integer, nullable=True),
    # What the call used, line by line, and the date of the prices (P12)
    Column("usage", JSONB, nullable=True),
    # What happened, in a sentence or two, written by a model after the call (P13)
    Column("summary", Text, nullable=True),
    Column("outcome", Text, nullable=True),
    Column("recording_path", Text, nullable=True),
    Column("script_id", Text, nullable=True),
    Column("line", Text, nullable=False, server_default="browser"),
    Column("flagged_for_review", Boolean, nullable=False, server_default=text("false")),
    Column("review_note", Text, nullable=True),
    Column("flagged_at", TIMESTAMP(timezone=True), nullable=True),
    _created(),
    CheckConstraint(_in("pipeline", PIPELINES), name="pipeline"),
    CheckConstraint(_in("channel", CHANNELS), name="channel"),
    CheckConstraint(_in("line", CALL_LINES), name="line"),
)

transcript_turns = Table(
    "transcript_turns",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column(
        "call_id", UUID(as_uuid=True), ForeignKey("calls.id", ondelete="CASCADE"), nullable=False
    ),
    Column("seq", Integer, nullable=False),
    Column("role", Text, nullable=False),
    Column("text", Text, nullable=False),
    Column("started_at", TIMESTAMP(timezone=True), nullable=True),
    Column("ended_at", TIMESTAMP(timezone=True), nullable=True),
    _created(),
    UniqueConstraint("call_id", "seq"),
    CheckConstraint(_in("role", TURN_ROLES), name="role"),
)

events_outbox = Table(
    "events_outbox",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("aggregate_type", Text, nullable=False),
    Column("aggregate_id", UUID(as_uuid=True), nullable=False),
    Column("event_type", Text, nullable=False),
    Column("payload", JSONB, nullable=False),
    # The trace and call the change was made in: its delivery belongs to them (P12)
    Column("traceparent", Text, nullable=True),
    Column("call_id", Text, nullable=True),
    _created(),
    Column("published_at", TIMESTAMP(timezone=True), nullable=True),
    Column("attempts", Integer, nullable=False, server_default=text("0")),
    Column("next_attempt_at", TIMESTAMP(timezone=True), nullable=True),
    Column("last_error", Text, nullable=True),
)
Index(
    "ix_events_outbox_unpublished",
    events_outbox.c.id,
    postgresql_where=events_outbox.c.published_at.is_(None),
)

guest_contacts = Table(
    "guest_contacts",
    metadata,
    Column("phone_hash", Text, primary_key=True),
    Column("phone_encrypted", Text, nullable=True),
    Column("whatsapp_consent", Boolean, nullable=False, server_default=text("false")),
    Column("whatsapp_consented_at", TIMESTAMP(timezone=True), nullable=True),
    Column("last_inbound_at", TIMESTAMP(timezone=True), nullable=True),
    _created(),
    _updated(),
    CheckConstraint("char_length(phone_hash) = 64", name="phone_hash_length"),
)

processed_webhooks = Table(
    "processed_webhooks",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("source", Text, nullable=False),
    Column("event_id", Text, nullable=False),
    Column("received_at", TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("source", "event_id"),
)

# Who may call while the demo is public (P14). Codes and passes are stored as hashes.
demo_invites = Table(
    "demo_invites",
    metadata,
    _uuid_pk(),
    Column("code_hash", Text, nullable=False, unique=True),
    Column("label", Text, nullable=False),
    Column("calls_per_day", Integer, nullable=False),
    Column("expires_at", TIMESTAMP(timezone=True), nullable=False),
    Column("revoked_at", TIMESTAMP(timezone=True), nullable=True),
    _created(),
    CheckConstraint("calls_per_day BETWEEN 1 AND 100", name="calls_per_day_range"),
)

demo_passes = Table(
    "demo_passes",
    metadata,
    Column("token_hash", Text, primary_key=True),
    Column(
        "invite_id",
        UUID(as_uuid=True),
        ForeignKey("demo_invites.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("expires_at", TIMESTAMP(timezone=True), nullable=False),
    Column("redeemed_at", TIMESTAMP(timezone=True), nullable=True),
    _created(),
)
Index("ix_demo_passes_invite_id_created_at", demo_passes.c.invite_id, demo_passes.c.created_at)

# What calls cost that guests have deleted, per day and without saying which: the money is
# spent all the same, and deleting calls must not make room for more.
deleted_call_costs = Table(
    "deleted_call_costs",
    metadata,
    Column("day", Date, primary_key=True),
    Column("paise", BigInteger, nullable=False),
)

# Tables whose rows are created by guests and staff at runtime (tests truncate these).
RUNTIME_TABLES = (
    "transcript_turns",
    "calls",
    "order_lines",
    "orders",
    "order_counters",
    "cart_lines",
    "carts",
    "guest_contacts",
    "events_outbox",
    "processed_webhooks",
    "demo_passes",
    "demo_invites",
    "deleted_call_costs",
)
