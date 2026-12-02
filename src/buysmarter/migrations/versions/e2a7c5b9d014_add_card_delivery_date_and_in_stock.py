"""add cards.delivery_date and cards.in_stock

Revision ID: e2a7c5b9d014
Revises: c4d81f6a2b93
Create Date: 2026-12-02 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e2a7c5b9d014"
down_revision: str | None = "c4d81f6a2b93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("cards", sa.Column("delivery_date", sa.String(length=10), nullable=True))
    op.add_column(
        "cards", sa.Column("in_stock", sa.Boolean(), server_default=sa.true(), nullable=False)
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("cards", "in_stock")
    op.drop_column("cards", "delivery_date")
