"""Persist immutable UTC-day baselines bound to their source account snapshot."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261229_0012"
down_revision = "20261227_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "daily_account_baselines",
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
            "source_snapshot_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("exchange_account_snapshots.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("exchange", sa.String(length=24), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("utc_date", sa.Date(), nullable=False),
        sa.Column("baseline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("credential_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("source_snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("quote_currency", sa.String(length=12), nullable=False),
        sa.Column("total_equity", sa.String(length=80), nullable=False),
        sa.Column("gross_exposure", sa.String(length=80), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.UniqueConstraint(
            "connection_id", "utc_date",
            name="uq_daily_account_baselines_connection_day",
        ),
        sa.CheckConstraint(
            "exchange = 'binance_spot'",
            name="ck_daily_account_baselines_exchange",
        ),
        sa.CheckConstraint(
            "environment = 'testnet'",
            name="ck_daily_account_baselines_environment",
        ),
        sa.CheckConstraint(
            "length(credential_fingerprint) = 64",
            name="ck_daily_account_baselines_credential_fingerprint",
        ),
        sa.CheckConstraint(
            "length(source_snapshot_hash) = 64",
            name="ck_daily_account_baselines_source_snapshot_hash",
        ),
        sa.CheckConstraint(
            "length(content_hash) = 64",
            name="ck_daily_account_baselines_content_hash",
        ),
    )
    op.create_index(
        "ix_daily_account_baselines_workspace_connection_day",
        "daily_account_baselines",
        ["workspace_id", "connection_id", "utc_date"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_daily_account_baselines_workspace_connection_day",
        table_name="daily_account_baselines",
    )
    op.drop_table("daily_account_baselines")
