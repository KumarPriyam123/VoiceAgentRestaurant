"""Usage breakdown per call and trace context on outbox events (P12)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-24 12:00:00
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
    op.add_column("calls", sa.Column("usage", postgresql.JSONB(), nullable=True), schema="app")
    op.add_column("events_outbox", sa.Column("traceparent", sa.Text(), nullable=True), schema="app")
    op.add_column("events_outbox", sa.Column("call_id", sa.Text(), nullable=True), schema="app")


def downgrade() -> None:
    op.drop_column("events_outbox", "call_id", schema="app")
    op.drop_column("events_outbox", "traceparent", schema="app")
    op.drop_column("calls", "usage", schema="app")
