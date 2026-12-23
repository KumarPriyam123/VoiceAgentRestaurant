"""A short summary of each finished call (P13)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-24 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("summary", sa.Text(), nullable=True), schema="app")


def downgrade() -> None:
    op.drop_column("calls", "summary", schema="app")
