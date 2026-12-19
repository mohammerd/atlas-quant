"""Authenticated workspace-scoped agent-session history endpoints."""
from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from atlas_quant.agents.contracts import AgentRole
from atlas_quant.api.agent_session_store import (
    create_agent_session,
    get_agent_messages,
    get_agent_session,
    list_agent_sessions,
)
from atlas_quant.api.auth import AuthenticatedPrincipal, require_authenticated_principal
from atlas_quant.api.database import get_session
from atlas_quant.api.models import AgentSession, WorkspaceRole
from atlas_quant.api.workspaces import (
    READ_ROLES,
    RESEARCH_ROLES,
    WorkspaceNotFound,
    WorkspacePermissionDenied,
    require_workspace_role,
)

router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}/agent-sessions",
    tags=["agent-sessions"],
)


class AgentSessionCreate(BaseModel):
    role: AgentRole
    title: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("title must not be blank")
        return normalized


class AgentSessionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    role: AgentRole
    title: str
    status: str
    created_at: datetime
    updated_at: datetime


class AgentMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    speaker: str
    sequence_number: int
    content: str
    created_at: datetime


class AgentSessionListResponse(BaseModel):
    sessions: list[AgentSessionSummary]


class AgentSessionDetailResponse(AgentSessionSummary):
    messages: list[AgentMessageResponse]
    message_count: int
    messages_truncated: bool


def _require_role(
    db: Session,
    principal: AuthenticatedPrincipal,
    workspace_id: UUID,
    allowed_roles: Collection[WorkspaceRole],
) -> None:
    try:
        require_workspace_role(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            allowed_roles=allowed_roles,
        )
    except WorkspaceNotFound as exc:
        raise HTTPException(status_code=404, detail="Workspace not found") from exc
    except WorkspacePermissionDenied as exc:
        raise HTTPException(status_code=403, detail="Workspace permission denied") from exc


def _require_session(
    db: Session,
    principal: AuthenticatedPrincipal,
    workspace_id: UUID,
    session_id: UUID,
) -> AgentSession:
    try:
        return get_agent_session(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            session_id=session_id,
        )
    except WorkspaceNotFound as exc:
        raise HTTPException(status_code=404, detail="Agent session not found") from exc


@router.post("", response_model=AgentSessionSummary, status_code=status.HTTP_201_CREATED)
def create_session(
    workspace_id: UUID,
    payload: AgentSessionCreate,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> AgentSession:
    """Create an empty session for a member allowed to perform research."""
    _require_role(db, principal, workspace_id, RESEARCH_ROLES)
    try:
        record = create_agent_session(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            role=payload.role,
            title=payload.title,
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return record


@router.get("", response_model=AgentSessionListResponse)
def list_sessions(
    workspace_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> AgentSessionListResponse:
    """List session metadata for active members; transcripts are fetched separately."""
    _require_role(db, principal, workspace_id, READ_ROLES)
    records = list_agent_sessions(
        db,
        user_id=principal.user_id,
        workspace_id=workspace_id,
        limit=limit,
    )
    return AgentSessionListResponse(sessions=records)


@router.get("/{session_id}", response_model=AgentSessionDetailResponse)
def read_session(
    workspace_id: UUID,
    session_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> AgentSessionDetailResponse:
    """Read one workspace-owned session and its bounded visible transcript."""
    record = _require_session(db, principal, workspace_id, session_id)
    messages, total = get_agent_messages(
        db,
        user_id=principal.user_id,
        workspace_id=workspace_id,
        session_id=session_id,
        limit=200,
    )
    return AgentSessionDetailResponse(
        id=record.id,
        workspace_id=record.workspace_id,
        role=AgentRole(record.role),
        title=record.title,
        status=record.status,
        created_at=record.created_at,
        updated_at=record.updated_at,
        messages=messages,
        message_count=total,
        messages_truncated=total > len(messages),
    )
