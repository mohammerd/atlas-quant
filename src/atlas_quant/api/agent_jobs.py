"""Authenticated workspace API for submitting and controlling durable agent jobs."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from atlas_quant.api.agent_job_store import (
    enqueue_agent_job,
    get_agent_job,
    list_agent_jobs,
    request_agent_job_cancellation,
)
from atlas_quant.api.auth import AuthenticatedPrincipal, require_authenticated_principal
from atlas_quant.api.database import get_session
from atlas_quant.api.models import AgentJob
from atlas_quant.api.workspaces import (
    WorkspaceNotFound,
    READ_ROLES,
    WorkspacePermissionDenied,
    require_workspace_role,
)

router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}/agent-jobs",
    tags=["agent-jobs"],
)


class AgentJobCreate(BaseModel):
    session_id: UUID
    task: str = Field(min_length=1, max_length=10_000)
    context: dict[str, object] = Field(default_factory=dict)

    @field_validator("task")
    @classmethod
    def normalize_task(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("task must not be blank")
        return normalized


class AgentJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    session_id: UUID
    workspace_id: UUID
    role: str
    status: str
    task: str
    attempts: int
    max_attempts: int
    cancel_requested_at: datetime | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    result: dict[str, object] | None
    error_code: str | None


class AgentJobListResponse(BaseModel):
    jobs: list[AgentJobResponse]
    limit: int


def _raise_workspace_error(exc: Exception) -> None:
    if isinstance(exc, WorkspaceNotFound):
        raise HTTPException(status_code=404, detail="Workspace or agent job not found") from exc
    if isinstance(exc, WorkspacePermissionDenied):
        raise HTTPException(status_code=403, detail="Workspace permission denied") from exc
    raise exc


@router.post("", response_model=AgentJobResponse, status_code=status.HTTP_202_ACCEPTED)
def submit_agent_job(
    workspace_id: UUID,
    payload: AgentJobCreate,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> AgentJob:
    """Queue one bounded execution; never call a model in the HTTP request."""
    try:
        job = enqueue_agent_job(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            session_id=payload.session_id,
            task=payload.task,
            context=payload.context,
        )
        db.commit()
    except (WorkspaceNotFound, WorkspacePermissionDenied) as exc:
        db.rollback()
        _raise_workspace_error(exc)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return job


@router.get("", response_model=AgentJobListResponse)
def list_jobs(
    workspace_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    session_id: UUID | None = None,
) -> AgentJobListResponse:
    """List recent durable jobs for the active member of a workspace."""
    try:
        jobs = list_agent_jobs(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            session_id=session_id,
            limit=limit,
        )
    except (WorkspaceNotFound, WorkspacePermissionDenied) as exc:
        _raise_workspace_error(exc)
    return AgentJobListResponse(jobs=jobs, limit=limit)


@router.get("/{job_id}", response_model=AgentJobResponse)
def read_agent_job(
    workspace_id: UUID,
    job_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> AgentJob:
    try:
        return get_agent_job(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            job_id=job_id,
        )
    except (WorkspaceNotFound, WorkspacePermissionDenied) as exc:
        _raise_workspace_error(exc)


@router.post("/{job_id}/cancel", response_model=AgentJobResponse)
def cancel_agent_job(
    workspace_id: UUID,
    job_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> AgentJob:
    try:
        job = request_agent_job_cancellation(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            job_id=job_id,
        )
        db.commit()
        return job
    except (WorkspaceNotFound, WorkspacePermissionDenied) as exc:
        db.rollback()
        _raise_workspace_error(exc)
