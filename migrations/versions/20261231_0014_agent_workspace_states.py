"""Persist agent workspace snapshots outside ephemeral daemon filesystems.

Revision ID: 20261231_0014
Revises: 20261229_0013
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261231_0014"
down_revision = "20261229_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_workspace_states",
        sa.Column(
            "workspace_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("archive_data", sa.LargeBinary(), nullable=False),
        sa.Column("archive_sha256", sa.String(length=64), nullable=False),
        sa.Column("archive_size", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "archive_size BETWEEN 1 AND 25000000",
            name="ck_agent_workspace_states_archive_size",
        ),
        sa.CheckConstraint(
            "length(archive_sha256) = 64",
            name="ck_agent_workspace_states_archive_sha256",
        ),
        sa.CheckConstraint(
            "length(archive_data) = archive_size",
            name="ck_agent_workspace_states_archive_length",
        ),
    )
    op.create_table(
        "agent_workspace_locks",
        sa.Column(
            "workspace_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("lease_token", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )


def downgrade() -> None:
    op.drop_table("agent_workspace_locks")
    op.drop_table("agent_workspace_states")
