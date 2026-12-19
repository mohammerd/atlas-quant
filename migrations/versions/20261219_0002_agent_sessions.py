"""Add workspace-scoped durable agent sessions and visible messages."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261219_0002"
down_revision = "20261216_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_sessions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "role IN ('scout', 'quant', 'research', 'trader', 'portfolio', 'audit')",
            name="ck_agent_sessions_role",
        ),
        sa.CheckConstraint("status IN ('active', 'archived')", name="ck_agent_sessions_status"),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 120", name="ck_agent_sessions_title"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("id", "workspace_id", name="uq_agent_sessions_id_workspace"),
    )
    op.create_index(
        "ix_agent_sessions_workspace_updated", "agent_sessions", ["workspace_id", "updated_at"]
    )
    op.create_index("ix_agent_sessions_creator", "agent_sessions", ["created_by_user_id"])

    op.create_table(
        "agent_messages",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("session_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("speaker", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "speaker IN ('user', 'assistant')", name="ck_agent_messages_speaker"
        ),
        sa.CheckConstraint(
            "length(content) BETWEEN 1 AND 20000", name="ck_agent_messages_content"
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "workspace_id"],
            ["agent_sessions.id", "agent_sessions.workspace_id"],
            ondelete="CASCADE",
            name="fk_agent_messages_session_workspace",
        ),
    )
    op.create_index(
        "ix_agent_messages_session_created",
        "agent_messages",
        ["session_id", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_agent_messages_session_created", table_name="agent_messages")
    op.drop_table("agent_messages")
    op.drop_index("ix_agent_sessions_creator", table_name="agent_sessions")
    op.drop_index("ix_agent_sessions_workspace_updated", table_name="agent_sessions")
    op.drop_table("agent_sessions")
