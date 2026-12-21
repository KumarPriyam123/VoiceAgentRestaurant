"""Call review flags and order query indexes for staff console (P10)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21 13:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column(
            "flagged_for_review", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        schema="app",
    )
    op.add_column("calls", sa.Column("review_note", sa.Text(), nullable=True), schema="app")
    op.add_column(
        "calls",
        sa.Column("flagged_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        schema="app",
    )
    op.create_index(
        "ix_orders_business_date", "orders", ["restaurant_id", "business_date"], schema="app"
    )
    op.create_index("ix_orders_updated_at", "orders", ["restaurant_id", "updated_at"], schema="app")


def downgrade() -> None:
    op.drop_index("ix_orders_updated_at", table_name="orders", schema="app")
    op.drop_index("ix_orders_business_date", table_name="orders", schema="app")
    op.drop_column("calls", "flagged_at", schema="app")
    op.drop_column("calls", "review_note", schema="app")
    op.drop_column("calls", "flagged_for_review", schema="app")
