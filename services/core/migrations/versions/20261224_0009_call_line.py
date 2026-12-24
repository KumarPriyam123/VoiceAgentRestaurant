"""Whether a call came from a browser or from a phone (P15)

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-24 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column("line", sa.Text(), nullable=False, server_default="browser"),
        schema="app",
    )
    op.create_check_constraint(
        op.f("ck_calls_line"), "calls", "line IN ('browser', 'phone')", schema="app"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_calls_line"), "calls", schema="app", type_="check")
    op.drop_column("calls", "line", schema="app")
