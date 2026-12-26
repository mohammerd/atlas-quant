"""Add persistent human-approved trading mandates and audit events."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261226_0005"
down_revision = "20261220_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trading_mandates",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("mandate_id", sa.String(length=128), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("terms_json", sa.JSON(), nullable=False),
        sa.Column(
            "approved_by_user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "revoked_by_user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revocation_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.UniqueConstraint("id", "workspace_id", name="uq_trading_mandates_id_workspace"),
        sa.UniqueConstraint(
            "workspace_id",
            "mandate_id",
            name="uq_trading_mandates_workspace_mandate",
        ),
        sa.CheckConstraint(
            "length(mandate_id) BETWEEN 1 AND 128",
            name="ck_trading_mandates_id",
        ),
        sa.CheckConstraint(
            "length(fingerprint) = 64",
            name="ck_trading_mandates_fingerprint",
        ),
        sa.CheckConstraint(
            "(revoked_at IS NULL AND revoked_by_user_id IS NULL AND revocation_reason IS NULL) "
            "OR (revoked_at IS NOT NULL AND revoked_by_user_id IS NOT NULL "
            "AND revocation_reason IS NOT NULL)",
            name="ck_trading_mandates_revocation_consistent",
        ),
    )
    op.create_index(
        "ix_trading_mandates_workspace_created",
        "trading_mandates",
        ["workspace_id", "created_at"],
    )
    op.create_index(
        "ix_trading_mandates_workspace_revoked",
        "trading_mandates",
        ["workspace_id", "revoked_at"],
    )

    op.create_table(
        "trading_mandate_events",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("mandate_record_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=16), nullable=False),
        sa.Column(
            "actor_user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("previous_hash", sa.String(length=64), nullable=False),
        sa.Column("event_hash", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["mandate_record_id", "workspace_id"],
            ["trading_mandates.id", "trading_mandates.workspace_id"],
            ondelete="CASCADE",
            name="fk_trading_mandate_events_mandate_workspace",
        ),
        sa.UniqueConstraint(
            "mandate_record_id",
            "sequence_number",
            name="uq_trading_mandate_events_sequence",
        ),
        sa.CheckConstraint(
            "event_type IN ('approved', 'revoked')",
            name="ck_trading_mandate_events_type",
        ),
        sa.CheckConstraint(
            "sequence_number >= 1",
            name="ck_trading_mandate_events_sequence",
        ),
        sa.CheckConstraint(
            "length(previous_hash) = 64",
            name="ck_trading_mandate_events_previous_hash",
        ),
        sa.CheckConstraint(
            "length(event_hash) = 64",
            name="ck_trading_mandate_events_hash",
        ),
    )
    op.create_index(
        "ix_trading_mandate_events_workspace_time",
        "trading_mandate_events",
        ["workspace_id", "occurred_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_trading_mandate_events_workspace_time",
        table_name="trading_mandate_events",
    )
    op.drop_table("trading_mandate_events")
    op.drop_index(
        "ix_trading_mandates_workspace_revoked",
        table_name="trading_mandates",
    )
    op.drop_index(
        "ix_trading_mandates_workspace_created",
        table_name="trading_mandates",
    )
    op.drop_table("trading_mandates")
