"""Abandoned cart nudge tracking for n8n automations (P11)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-22 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "carts",
        sa.Column("abandoned_nudged_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        schema="app",
    )


def downgrade() -> None:
    op.drop_column("carts", "abandoned_nudged_at", schema="app")
