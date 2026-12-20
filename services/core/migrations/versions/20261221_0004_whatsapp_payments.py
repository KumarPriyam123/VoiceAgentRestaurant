"""WhatsApp contacts, order payment links/notifications, outbox retry backoff (P09)

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21 01:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "guest_contacts",
        sa.Column("phone_hash", sa.Text(), nullable=False),
        sa.Column("phone_encrypted", sa.Text(), nullable=True),
        sa.Column(
            "whatsapp_consent", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("whatsapp_consented_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_inbound_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(phone_hash) = 64", name="ck_guest_contacts_phone_hash_length"
        ),
        sa.PrimaryKeyConstraint("phone_hash", name="pk_guest_contacts"),
        schema="app",
    )

    op.add_column("orders", sa.Column("phone_hash", sa.Text(), nullable=True), schema="app")
    op.add_column("orders", sa.Column("payment_link_id", sa.Text(), nullable=True), schema="app")
    op.add_column("orders", sa.Column("payment_link_url", sa.Text(), nullable=True), schema="app")
    op.add_column(
        "orders",
        sa.Column("payment_link_expires_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        schema="app",
    )
    op.add_column("orders", sa.Column("payment_id", sa.Text(), nullable=True), schema="app")
    op.add_column(
        "orders",
        sa.Column("paid_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        schema="app",
    )
    op.add_column(
        "orders",
        sa.Column("placed_notified_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        schema="app",
    )
    op.add_column(
        "orders",
        sa.Column("paid_notified_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        schema="app",
    )
    op.create_index("ix_orders_phone_hash", "orders", ["phone_hash"], unique=False, schema="app")

    op.add_column(
        "events_outbox",
        sa.Column("next_attempt_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        schema="app",
    )
    op.add_column("events_outbox", sa.Column("last_error", sa.Text(), nullable=True), schema="app")


def downgrade() -> None:
    op.drop_column("events_outbox", "last_error", schema="app")
    op.drop_column("events_outbox", "next_attempt_at", schema="app")

    op.drop_index("ix_orders_phone_hash", table_name="orders", schema="app")
    op.drop_column("orders", "paid_notified_at", schema="app")
    op.drop_column("orders", "placed_notified_at", schema="app")
    op.drop_column("orders", "paid_at", schema="app")
    op.drop_column("orders", "payment_id", schema="app")
    op.drop_column("orders", "payment_link_expires_at", schema="app")
    op.drop_column("orders", "payment_link_url", schema="app")
    op.drop_column("orders", "payment_link_id", schema="app")
    op.drop_column("orders", "phone_hash", schema="app")

    op.drop_table("guest_contacts", schema="app")
