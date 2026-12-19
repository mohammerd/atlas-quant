"""Workspace-scoped persistence operations for completed agent conversations."""
from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from atlas_quant.agents.contracts import AgentRole
from atlas_quant.api.models import AgentMessage, AgentSession
from atlas_quant.api.workspaces import (
    READ_ROLES,
    RESEARCH_ROLES,
    WorkspaceNotFound,
    require_workspace_role,
)


def create_agent_session(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    role: AgentRole | str,
    title: str | None = None,
) -> AgentSession:
    """Create a durable session after checking active research membership."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=RESEARCH_ROLES,
    )
    try:
        selected_role = AgentRole(role)
    except ValueError as exc:
        raise ValueError("role is not a supported Atlas agent") from exc

    normalized_title = (title or f"{selected_role.value.title()} session").strip()
    if not normalized_title or len(normalized_title) > 120:
        raise ValueError("title must contain 1-120 characters")

    record = AgentSession(
        workspace_id=workspace_id,
        created_by_user_id=user_id,
        role=selected_role.value,
        title=normalized_title,
        status="active",
    )
    db.add(record)
    db.flush()
    return record


def list_agent_sessions(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    limit: int = 30,
) -> list[AgentSession]:
    """List sessions only after proving active membership in the selected workspace."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=READ_ROLES,
    )
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")

    statement = (
        select(AgentSession)
        .where(AgentSession.workspace_id == workspace_id)
        .order_by(AgentSession.updated_at.desc(), AgentSession.id.desc())
        .limit(limit)
    )
    return list(db.scalars(statement).all())


def get_agent_session(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    session_id: UUID,
) -> AgentSession:
    """Read one session using both the workspace selector and verified member."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=READ_ROLES,
    )
    statement = select(AgentSession).where(
        AgentSession.id == session_id,
        AgentSession.workspace_id == workspace_id,
    )
    record = db.scalar(statement)
    if record is None:
        raise WorkspaceNotFound("workspace session not found")
    return record


def get_agent_messages(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    session_id: UUID,
    limit: int = 200,
) -> tuple[list[AgentMessage], int]:
    """Return the newest bounded transcript page in chronological order."""
    get_agent_session(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        session_id=session_id,
    )
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("message limit must be an integer between 1 and 500")

    criteria = (
        AgentMessage.session_id == session_id,
        AgentMessage.workspace_id == workspace_id,
    )
    total = db.scalar(select(func.count()).select_from(AgentMessage).where(*criteria)) or 0
    statement = (
        select(AgentMessage)
        .where(*criteria)
        .order_by(AgentMessage.sequence_number.desc())
        .limit(limit)
    )
    messages = list(db.scalars(statement).all())
    messages.reverse()
    return messages, int(total)


def append_completed_agent_turn(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    session_id: UUID,
    user_content: str,
    assistant_content: str,
) -> tuple[AgentMessage, AgentMessage]:
    """Persist a completed visible turn atomically; hidden reasoning is never accepted."""
    record = get_agent_session(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        session_id=session_id,
    )
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=RESEARCH_ROLES,
    )
    # Lock the parent session before allocating sequence numbers. PostgreSQL holds
    # this row lock until commit, serialising concurrent appends to the same session.
    record = db.scalar(
        select(AgentSession)
        .where(
            AgentSession.id == session_id,
            AgentSession.workspace_id == workspace_id,
        )
        .with_for_update()
    )
    if record is None:
        raise WorkspaceNotFound("workspace session not found")
    last_sequence = db.scalar(
        select(func.coalesce(func.max(AgentMessage.sequence_number), 0)).where(
            AgentMessage.session_id == session_id,
            AgentMessage.workspace_id == workspace_id,
        )
    ) or 0
    next_sequence = int(last_sequence) + 1

    for label, content in (
        ("user_content", user_content),
        ("assistant_content", assistant_content),
    ):
        if not isinstance(content, str) or not content.strip() or len(content) > 20_000:
            raise ValueError(f"{label} must contain 1-20,000 characters")

    user_message = AgentMessage(
        session_id=session_id,
        workspace_id=workspace_id,
        speaker="user",
        sequence_number=next_sequence,
        content=user_content,
    )
    assistant_message = AgentMessage(
        session_id=session_id,
        workspace_id=workspace_id,
        speaker="assistant",
        sequence_number=next_sequence + 1,
        content=assistant_content,
    )
    record.updated_at = datetime.now(UTC)
    db.add_all((user_message, assistant_message))
    db.flush()
    return user_message, assistant_message
