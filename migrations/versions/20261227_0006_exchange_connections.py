"""Add encrypted workspace-owned exchange connections."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261227_0006"
down_revision = "20261226_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "exchange_connections",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "workspace_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "created_by_user_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False,
        ),
        sa.Column("exchange", sa.String(length=24), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=False),
        sa.Column("api_key_hint", sa.String(length=8), nullable=False),
        sa.Column("credential_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("credential_ciphertext", sa.Text(), nullable=True),
        sa.Column("credential_key_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("permission_summary", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="connected"),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=80), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "revoked_by_user_id", sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.UniqueConstraint(
            "workspace_id", "exchange", "credential_fingerprint",
            name="uq_exchange_connections_workspace_credential",
        ),
        sa.CheckConstraint(
            "exchange IN ('binance_spot', 'bitget_uta')",
            name="ck_exchange_connections_exchange",
        ),
        sa.CheckConstraint(
            "status IN ('connected', 'revoked', 'permission_changed')",
            name="ck_exchange_connections_status",
        ),
        sa.CheckConstraint(
            "length(label) BETWEEN 1 AND 80", name="ck_exchange_connections_label"
        ),
        sa.CheckConstraint(
            "length(credential_fingerprint) = 64",
            name="ck_exchange_connections_fingerprint",
        ),
    )
    op.create_index(
        "ix_exchange_connections_workspace_created",
        "exchange_connections",
        ["workspace_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_exchange_connections_workspace_created",
        table_name="exchange_connections",
    )
    op.drop_table("exchange_connections")
