"""Add a stable per-session sequence number to agent messages."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261219_0003"
down_revision = "20261219_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_messages",
        sa.Column("sequence_number", sa.Integer(), nullable=True),
    )

    messages = sa.table(
        "agent_messages",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("session_id", sa.Uuid(as_uuid=True)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("sequence_number", sa.Integer()),
    )
    connection = op.get_bind()
    existing = connection.execute(
        sa.select(messages.c.id, messages.c.session_id)
        .order_by(messages.c.session_id, messages.c.created_at, messages.c.id)
    )
    next_by_session = {}
    for row in existing:
        next_sequence = next_by_session.get(row.session_id, 0) + 1
        next_by_session[row.session_id] = next_sequence
        connection.execute(
            messages.update()
            .where(messages.c.id == row.id)
            .values(sequence_number=next_sequence)
        )

    with op.batch_alter_table("agent_messages") as batch_op:
        batch_op.alter_column(
            "sequence_number",
            existing_type=sa.Integer(),
            nullable=False,
        )
        batch_op.create_unique_constraint(
            "uq_agent_messages_session_sequence",
            ["session_id", "sequence_number"],
        )
    op.create_index(
        "ix_agent_messages_session_sequence",
        "agent_messages",
        ["session_id", "sequence_number"],
    )


def downgrade() -> None:
    op.drop_index("ix_agent_messages_session_sequence", table_name="agent_messages")
    with op.batch_alter_table("agent_messages") as batch_op:
        batch_op.drop_constraint(
            "uq_agent_messages_session_sequence",
            type_="unique",
        )
        batch_op.drop_column("sequence_number")
