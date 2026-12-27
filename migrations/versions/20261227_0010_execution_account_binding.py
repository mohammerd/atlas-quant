"""Persist the exact exchange account used to authorise a live order."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261227_0010"
down_revision = "20261227_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "execution_orders",
        sa.Column("account_connection_id", sa.String(length=128), nullable=True),
    )
    op.create_index(
        "ix_execution_orders_workspace_account",
        "execution_orders",
        ["workspace_id", "account_connection_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_execution_orders_workspace_account",
        table_name="execution_orders",
    )
    op.drop_column("execution_orders", "account_connection_id")
