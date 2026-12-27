"""Persist normalized exchange account snapshots for portfolio reconstruction."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261227_0008"
down_revision = "20261227_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "exchange_account_snapshots",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "connection_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("exchange_connections.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("exchange", sa.String(length=24), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "exchange IN ('binance_spot', 'bitget_uta')",
            name="ck_exchange_account_snapshots_exchange",
        ),
        sa.CheckConstraint(
            "length(content_hash) = 64",
            name="ck_exchange_account_snapshots_content_hash",
        ),
    )
    op.create_index(
        "ix_exchange_account_snapshots_workspace_connection_time",
        "exchange_account_snapshots",
        ["workspace_id", "connection_id", "captured_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_exchange_account_snapshots_workspace_connection_time",
        table_name="exchange_account_snapshots",
    )
    op.drop_table("exchange_account_snapshots")
