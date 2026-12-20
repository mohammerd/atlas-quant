"""Add durable workspace-scoped agent jobs."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261220_0004"
down_revision = "20261219_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_jobs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("session_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("context", sa.JSON(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("worker_id", sa.String(128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "role IN ('scout', 'quant', 'research', 'trader', 'portfolio', 'audit')",
            name="ck_agent_jobs_role",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ck_agent_jobs_status",
        ),
        sa.CheckConstraint("attempts >= 0 AND max_attempts = 1", name="ck_agent_jobs_attempts"),
        sa.CheckConstraint("length(task) BETWEEN 1 AND 10000", name="ck_agent_jobs_task"),
        sa.ForeignKeyConstraint(
            ["session_id", "workspace_id"],
            ["agent_sessions.id", "agent_sessions.workspace_id"],
            ondelete="CASCADE",
            name="fk_agent_jobs_session_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"], ["users.id"], ondelete="RESTRICT"
        ),
    )
    op.create_index("ix_agent_jobs_queue", "agent_jobs", ["status", "created_at", "id"])
    op.create_index("ix_agent_jobs_workspace_created", "agent_jobs", ["workspace_id", "created_at"])
    op.create_index("ix_agent_jobs_session_created", "agent_jobs", ["session_id", "created_at"])
    op.create_index("ix_agent_jobs_lease", "agent_jobs", ["status", "lease_expires_at"])


def downgrade() -> None:
    op.drop_index("ix_agent_jobs_lease", table_name="agent_jobs")
    op.drop_index("ix_agent_jobs_session_created", table_name="agent_jobs")
    op.drop_index("ix_agent_jobs_workspace_created", table_name="agent_jobs")
    op.drop_index("ix_agent_jobs_queue", table_name="agent_jobs")
    op.drop_table("agent_jobs")
