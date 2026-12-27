"""Add persistent workspace live execution ledger and halt state."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261227_0007"
down_revision = "20261227_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "execution_orders",
        sa.Column("order_id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("intent_id", sa.String(length=128), nullable=False),
        sa.Column("client_order_id", sa.String(length=36), nullable=False, unique=True),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("request_json", sa.Text(), nullable=False),
        sa.Column("pretrade_json", sa.Text(), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approval_actor_id", sa.String(length=255), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approval_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("venue_order_id", sa.String(length=128), nullable=True),
        sa.Column("receipt_json", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "workspace_id", "intent_id", name="uq_execution_orders_workspace_intent"
        ),
        sa.UniqueConstraint("order_id", "workspace_id", name="uq_execution_orders_id_workspace"),
        sa.CheckConstraint(
            "state IN ('awaiting_approval', 'blocked', 'approved', 'submitting', 'unknown', "
            "'submitted', 'partially_filled', 'filled', 'cancelled', 'rejected')",
            name="ck_execution_orders_state",
        ),
        sa.CheckConstraint("length(fingerprint) = 64", name="ck_execution_orders_fingerprint"),
    )
    op.create_index(
        "ix_execution_orders_workspace_created", "execution_orders", ["workspace_id", "created_at"]
    )
    op.create_index(
        "ix_execution_orders_workspace_state", "execution_orders", ["workspace_id", "state"]
    )

    op.create_table(
        "execution_events",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("order_id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("previous_hash", sa.String(length=64), nullable=False),
        sa.Column("event_hash", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_id", "workspace_id"],
            ["execution_orders.order_id", "execution_orders.workspace_id"],
            ondelete="CASCADE",
            name="fk_execution_events_order_workspace",
        ),
        sa.UniqueConstraint("order_id", "sequence_number", name="uq_execution_events_sequence"),
        sa.CheckConstraint("sequence_number >= 1", name="ck_execution_events_sequence"),
        sa.CheckConstraint("length(previous_hash) = 64", name="ck_execution_events_previous_hash"),
        sa.CheckConstraint("length(event_hash) = 64", name="ck_execution_events_hash"),
    )
    op.create_index(
        "ix_execution_events_workspace_time", "execution_events", ["workspace_id", "occurred_at"]
    )

    op.create_table(
        "execution_halts",
        sa.Column(
            "workspace_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True, nullable=False,
        ),
        sa.Column("halted", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("actor_id", sa.String(length=255), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "execution_halt_events",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("halted", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("actor_id", sa.String(length=255), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("previous_hash", sa.String(length=64), nullable=False),
        sa.Column("event_hash", sa.String(length=64), nullable=False),
        sa.UniqueConstraint(
            "workspace_id", "sequence_number", name="uq_execution_halt_events_sequence"
        ),
        sa.CheckConstraint("sequence_number >= 1", name="ck_execution_halt_events_sequence"),
        sa.CheckConstraint("length(previous_hash) = 64", name="ck_execution_halt_events_previous_hash"),
        sa.CheckConstraint("length(event_hash) = 64", name="ck_execution_halt_events_hash"),
    )
    op.create_index(
        "ix_execution_halt_events_workspace_time",
        "execution_halt_events",
        ["workspace_id", "occurred_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_execution_halt_events_workspace_time", table_name="execution_halt_events")
    op.drop_table("execution_halt_events")
    op.drop_table("execution_halts")
    op.drop_index("ix_execution_events_workspace_time", table_name="execution_events")
    op.drop_table("execution_events")
    op.drop_index("ix_execution_orders_workspace_state", table_name="execution_orders")
    op.drop_index("ix_execution_orders_workspace_created", table_name="execution_orders")
    op.drop_table("execution_orders")
