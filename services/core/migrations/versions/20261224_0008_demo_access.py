"""Invite codes and single-use passes for the public demo (P14)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-24 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "demo_invites",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("calls_per_day", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_demo_invites")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_demo_invites_code_hash")),
        sa.CheckConstraint(
            "calls_per_day BETWEEN 1 AND 100", name=op.f("ck_demo_invites_calls_per_day_range")
        ),
        schema="app",
    )
    op.create_table(
        "demo_passes",
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("invite_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("redeemed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("token_hash", name=op.f("pk_demo_passes")),
        sa.ForeignKeyConstraint(
            ["invite_id"],
            ["app.demo_invites.id"],
            name=op.f("fk_demo_passes_invite_id_demo_invites"),
            ondelete="CASCADE",
        ),
        schema="app",
    )
    op.create_index(
        "ix_demo_passes_invite_id_created_at",
        "demo_passes",
        ["invite_id", "created_at"],
        schema="app",
    )
    op.create_table(
        "deleted_call_costs",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("paise", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("day", name=op.f("pk_deleted_call_costs")),
        schema="app",
    )


def downgrade() -> None:
    op.drop_table("deleted_call_costs", schema="app")
    op.drop_table("demo_passes", schema="app")
    op.drop_table("demo_invites", schema="app")
