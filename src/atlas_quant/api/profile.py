"""Authenticated current-user and workspace bootstrap endpoint."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas_quant.api.auth import AuthenticatedPrincipal, require_authenticated_principal
from atlas_quant.api.database import get_session
from atlas_quant.api.models import User, Workspace, WorkspaceMembership
from atlas_quant.api.workspaces import create_workspace


router = APIRouter(prefix="/api/v1", tags=["identity"])


class WorkspaceSummary(BaseModel):
    id: UUID
    name: str
    role: str


class CurrentUserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str | None
    display_name: str | None
    created_at: datetime
    workspaces: list[WorkspaceSummary]


def _list_workspaces(db: Session, *, user_id: UUID) -> list[WorkspaceSummary]:
    records = db.execute(
        select(Workspace, WorkspaceMembership.role)
        .join(WorkspaceMembership, WorkspaceMembership.workspace_id == Workspace.id)
        .where(
            WorkspaceMembership.user_id == user_id,
            WorkspaceMembership.revoked_at.is_(None),
        )
        .order_by(Workspace.created_at, Workspace.id)
    ).all()
    return [
        WorkspaceSummary(id=workspace.id, name=workspace.name, role=role)
        for workspace, role in records
    ]


@router.get("/me", response_model=CurrentUserResponse)
def read_current_user(
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> CurrentUserResponse:
    """Return the authenticated Atlas account and ensure its first workspace exists."""
    user = db.get(User, principal.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Account is not active")

    workspaces = _list_workspaces(db, user_id=user.id)
    if not workspaces:
        create_workspace(db, owner_user_id=user.id, name="Atlas Quant")
        db.commit()
        workspaces = _list_workspaces(db, user_id=user.id)

    return CurrentUserResponse(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        created_at=user.created_at,
        workspaces=workspaces,
    )
