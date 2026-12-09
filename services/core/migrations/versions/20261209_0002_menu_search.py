"""menu search: trigram terms, full text, embeddings

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09 05:00:00

Enables the ``vector`` (pgvector) and ``pg_trgm`` extensions in the database.
They stay installed on downgrade: other schemas may use them, and dropping an
extension is not this schema's decision.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBEDDING_DIM = 384  # frozen here; schema.EMBEDDING_DIM may change in a later migration


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.add_column(
        "menu_categories",
        sa.Column(
            "tags", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False
        ),
        schema="app",
    )
    op.add_column(
        "menu_items",
        sa.Column("search_text", sa.Text(), server_default=sa.text("''"), nullable=False),
        schema="app",
    )
    op.add_column(
        "menu_items",
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple'::regconfig, search_text)", persisted=True),
            nullable=True,
        ),
        schema="app",
    )
    op.add_column("menu_items", sa.Column("doc_hash", sa.Text(), nullable=True), schema="app")
    op.add_column(
        "menu_items", sa.Column("embedding", VECTOR(EMBEDDING_DIM), nullable=True), schema="app"
    )
    op.add_column(
        "menu_items", sa.Column("embedding_model", sa.Text(), nullable=True), schema="app"
    )
    op.add_column(
        "menu_items", sa.Column("embedding_doc_hash", sa.Text(), nullable=True), schema="app"
    )
    op.create_index(
        "ix_menu_items_search_tsv",
        "menu_items",
        ["search_tsv"],
        unique=False,
        schema="app",
        postgresql_using="gin",
    )
    op.create_index(
        "ix_menu_items_embedding",
        "menu_items",
        ["embedding"],
        unique=False,
        schema="app",
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.create_table(
        "menu_search_terms",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("term", sa.Text(), nullable=False),
        sa.Column("folded", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('name', 'alias', 'tag')", name=op.f("ck_menu_search_terms_kind")
        ),
        sa.CheckConstraint("folded <> ''", name=op.f("ck_menu_search_terms_folded_not_empty")),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["app.menu_items.id"],
            name=op.f("fk_menu_search_terms_item_id_menu_items"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_menu_search_terms")),
        sa.UniqueConstraint(
            "item_id", "kind", "folded", name=op.f("uq_menu_search_terms_item_id_kind_folded")
        ),
        schema="app",
    )


def downgrade() -> None:
    op.drop_table("menu_search_terms", schema="app")
    op.drop_index("ix_menu_items_embedding", table_name="menu_items", schema="app")
    op.drop_index("ix_menu_items_search_tsv", table_name="menu_items", schema="app")
    for column in (
        "embedding_doc_hash",
        "embedding_model",
        "embedding",
        "doc_hash",
        "search_tsv",
        "search_text",
    ):
        op.drop_column("menu_items", column, schema="app")
    op.drop_column("menu_categories", "tags", schema="app")
