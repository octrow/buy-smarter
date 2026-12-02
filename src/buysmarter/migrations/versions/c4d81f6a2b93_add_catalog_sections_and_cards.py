"""add catalog_sections and cards

Revision ID: c4d81f6a2b93
Revises: 7b2e4c9d1a05
Create Date: 2026-12-02 16:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "c4d81f6a2b93"
down_revision: str | None = "7b2e4c9d1a05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "catalog_sections",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("code", sa.String(length=256), nullable=False),
        sa.Column("parent_code", sa.String(length=256), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("path", _JSON, nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("auto_priority", sa.Integer(), nullable=False),
        sa.Column("user_priority", sa.Integer(), nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source", "code", name="uq_catalog_sections_source_code"),
        sa.CheckConstraint("auto_priority BETWEEN 0 AND 3", name="ck_catalog_sections_auto_priority"),
        sa.CheckConstraint("user_priority BETWEEN 0 AND 3", name="ck_catalog_sections_user_priority"),
    )
    op.create_table(
        "cards",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("section_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("price", sa.Integer(), nullable=False),
        sa.Column("delivery", sa.String(length=32), nullable=True),
        sa.Column("image_urls", _JSON, nullable=False),
        sa.Column("gift_appeal", sa.Float(), nullable=True),
        sa.Column("gift_mark", sa.Integer(), nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["section_id"], ["catalog_sections.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("product_id", name="uq_cards_product_id"),
        sa.CheckConstraint("gift_mark BETWEEN 0 AND 3", name="ck_cards_gift_mark"),
    )
    op.create_index("ix_cards_section_id", "cards", ["section_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_cards_section_id", table_name="cards")
    op.drop_table("cards")
    op.drop_table("catalog_sections")
