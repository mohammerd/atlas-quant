"""Workspace creation and role-based access checks.

These helpers accept only an internal user ID obtained from a verified identity
mapping. They never accept user IDs from request bodies or query parameters.
"""
from __future__ import annotations

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas_quant.api.models import User, Workspace, WorkspaceMembership, WorkspaceRole


class WorkspaceNotFound(Exception):
    """The workspace is absent or the caller is not an active member."""


class WorkspacePermissionDenied(Exception):
    """The active member does not hold a required workspace role."""


READ_ROLES = frozenset(WorkspaceRole)
RESEARCH_ROLES = frozenset(
    {WorkspaceRole.OWNER, WorkspaceRole.ADMIN, WorkspaceRole.RESEARCHER}
)
REVIEW_ROLES = frozenset({WorkspaceRole.OWNER, WorkspaceRole.ADMIN, WorkspaceRole.REVIEWER})
ADMIN_ROLES = frozenset({WorkspaceRole.OWNER, WorkspaceRole.ADMIN})


def create_workspace(session: Session, *, owner_user_id: UUID, name: str) -> Workspace:
    """Create a workspace and its owner membership in the caller's transaction."""
    normalized_name = name.strip()
    if not normalized_name or len(normalized_name) > 120:
        raise ValueError("workspace name must contain 1-120 characters")

    owner = session.get(User, owner_user_id)
    if owner is None or not owner.is_active:
        raise WorkspaceNotFound("active workspace owner not found")

    workspace = Workspace(name=normalized_name, created_by_user_id=owner_user_id)
    session.add(workspace)
    session.flush()
    session.add(
        WorkspaceMembership(
            user_id=owner_user_id,
            workspace_id=workspace.id,
            role=WorkspaceRole.OWNER.value,
        )
    )
    session.flush()
    return workspace


def require_workspace_role(
    session: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    allowed_roles: Collection[WorkspaceRole],
) -> WorkspaceMembership:
    """Return active membership or raise a non-enumerating access error."""
    statement = (
        select(WorkspaceMembership)
        .join(User, User.id == WorkspaceMembership.user_id)
        .where(
            WorkspaceMembership.user_id == user_id,
            WorkspaceMembership.workspace_id == workspace_id,
            WorkspaceMembership.revoked_at.is_(None),
            User.is_active.is_(True),
        )
    )
    membership = session.scalar(statement)
    if membership is None:
        raise WorkspaceNotFound("workspace not found")

    try:
        actual_role = WorkspaceRole(membership.role)
    except ValueError as exc:
        raise WorkspacePermissionDenied("workspace membership role is invalid") from exc

    if actual_role not in allowed_roles:
        raise WorkspacePermissionDenied("workspace role does not permit this action")
    return membership
