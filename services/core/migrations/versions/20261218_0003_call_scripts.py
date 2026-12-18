"""calls: the test script a call was made from

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18 09:00:00

``script_id`` is set when a person makes a call from a written script to compare the
voice pipelines (``evals/voice``); it is null for every other call.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("script_id", sa.Text(), nullable=True), schema="app")


def downgrade() -> None:
    op.drop_column("calls", "script_id", schema="app")
