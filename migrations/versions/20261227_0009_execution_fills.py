"""Persist individual provider execution fills and fee details."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261227_0009"
down_revision = "20261227_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "execution_fills",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("order_id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("provider_fill_id", sa.String(length=128), nullable=False),
        sa.Column("venue_order_id", sa.String(length=128), nullable=False),
        sa.Column("client_order_id", sa.String(length=36), nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("quantity", sa.String(length=80), nullable=False),
        sa.Column("price", sa.String(length=80), nullable=False),
        sa.Column("fees", sa.JSON(), nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id", "workspace_id"],
            ["execution_orders.order_id", "execution_orders.workspace_id"],
            ondelete="CASCADE",
            name="fk_execution_fills_order_workspace",
        ),
        sa.UniqueConstraint(
            "order_id", "provider", "provider_fill_id",
            name="uq_execution_fills_provider_fill",
        ),
        sa.CheckConstraint(
            "provider IN ('binance_spot', 'bitget_uta')",
            name="ck_execution_fills_provider",
        ),
        sa.CheckConstraint(
            "length(content_hash) = 64",
            name="ck_execution_fills_content_hash",
        ),
    )
    op.create_index(
        "ix_execution_fills_workspace_order_time",
        "execution_fills",
        ["workspace_id", "order_id", "executed_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_execution_fills_workspace_order_time",
        table_name="execution_fills",
    )
    op.drop_table("execution_fills")
