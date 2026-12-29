"""Persist credential-bound sandbox execution sessions.

Revision ID: 20261229_0013
Revises: 20261229_0012
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261229_0013"
down_revision = "20261229_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "execution_sessions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "connection_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("exchange_connections.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "baseline_snapshot_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("exchange_account_snapshots.id", ondelete="RESTRICT"), nullable=False,
        ),
        sa.Column("exchange", sa.String(length=24), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("credential_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("baseline_snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("quote_currency", sa.String(length=12), nullable=False),
        sa.Column("baseline_equity", sa.String(length=80), nullable=False),
        sa.Column("peak_equity", sa.String(length=80), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by_user_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "exchange = 'binance_spot'",
            name="ck_execution_sessions_exchange",
        ),
        sa.CheckConstraint(
            "environment = 'testnet'",
            name="ck_execution_sessions_environment",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'closed', 'invalidated')",
            name="ck_execution_sessions_status",
        ),
        sa.CheckConstraint(
            "length(credential_fingerprint) = 64",
            name="ck_execution_sessions_credential_fingerprint",
        ),
        sa.CheckConstraint(
            "length(baseline_snapshot_hash) = 64",
            name="ck_execution_sessions_baseline_snapshot_hash",
        ),
    )
    op.create_index(
        "ix_execution_sessions_workspace_connection_started",
        "execution_sessions",
        ["workspace_id", "connection_id", "started_at"],
    )
    op.create_index(
        "uq_execution_sessions_one_active_per_connection",
        "execution_sessions",
        ["connection_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_execution_sessions_one_active_per_connection",
        table_name="execution_sessions",
    )
    op.drop_index(
        "ix_execution_sessions_workspace_connection_started",
        table_name="execution_sessions",
    )
    op.drop_table("execution_sessions")
