"""Durable job queue and workspace-scoped agent job state transitions."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from atlas_quant.agents.contracts import AgentRequest
from atlas_quant.api.models import AgentJob, AgentMessage, AgentSession
from atlas_quant.api.workspaces import (
    READ_ROLES,
    RESEARCH_ROLES,
    WorkspaceNotFound,
    WorkspacePermissionDenied,
    require_workspace_role,
)


def enqueue_agent_job(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    session_id: UUID,
    task: str,
    context: dict[str, object] | None = None,
) -> AgentJob:
    """Atomically persist a queued job and its visible user message."""
    request_id = str(uuid4())
    request = AgentRequest(request_id=request_id, task=task, context=context or {})
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=RESEARCH_ROLES,
    )
    session = db.scalar(
        select(AgentSession)
        .where(
            AgentSession.id == session_id,
            AgentSession.workspace_id == workspace_id,
        )
        .with_for_update()
    )
    if session is None:
        raise WorkspaceNotFound("agent session not found")
    if session.status != "active":
        raise ValueError("archived agent sessions cannot accept new jobs")

    latest_sequence = db.scalar(
        select(func.coalesce(func.max(AgentMessage.sequence_number), 0)).where(
            AgentMessage.session_id == session_id,
            AgentMessage.workspace_id == workspace_id,
        )
    ) or 0
    job = AgentJob(
        id=UUID(request_id),
        session_id=session_id,
        workspace_id=workspace_id,
        requested_by_user_id=user_id,
        role=session.role,
        status="queued",
        task=request.task,
        context=dict(request.context),
        attempts=0,
        max_attempts=1,
    )
    message = AgentMessage(
        session_id=session_id,
        workspace_id=workspace_id,
        speaker="user",
        sequence_number=int(latest_sequence) + 1,
        content=request.task,
    )
    session.updated_at = datetime.now(UTC)
    db.add_all((job, message))
    db.flush()
    return job


def list_agent_jobs(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    session_id: UUID | None = None,
    limit: int = 50,
) -> list[AgentJob]:
    """List recent jobs after verifying current membership in the workspace."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=READ_ROLES,
    )
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    statement = select(AgentJob).where(AgentJob.workspace_id == workspace_id)
    if session_id is not None:
        statement = statement.where(AgentJob.session_id == session_id)
    statement = statement.order_by(
        AgentJob.created_at.desc(), AgentJob.id.desc()
    ).limit(limit)
    return list(db.scalars(statement).all())


def get_agent_job(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    job_id: UUID,
) -> AgentJob:
    """Read a job only after checking current workspace membership."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=READ_ROLES,
    )
    job = db.scalar(
        select(AgentJob).where(
            AgentJob.id == job_id,
            AgentJob.workspace_id == workspace_id,
        )
    )
    if job is None:
        raise WorkspaceNotFound("agent job not found")
    return job


def request_agent_job_cancellation(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    job_id: UUID,
) -> AgentJob:
    """Cancel queued work immediately or request cooperative cancellation if running."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=RESEARCH_ROLES,
    )
    job = db.scalar(
        select(AgentJob)
        .where(
            AgentJob.id == job_id,
            AgentJob.workspace_id == workspace_id,
        )
        .with_for_update()
    )
    if job is None:
        raise WorkspaceNotFound("agent job not found")
    if job.status == "queued":
        job.status = "cancelled"
        job.completed_at = datetime.now(UTC)
    elif job.status == "running" and job.cancel_requested_at is None:
        job.cancel_requested_at = datetime.now(UTC)
    db.flush()
    return job


def claim_next_agent_job(
    db: Session,
    *,
    worker_id: str,
    lease_seconds: int = 300,
) -> AgentJob | None:
    """Claim one queued job; expired running jobs fail closed instead of replaying."""
    if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 128:
        raise ValueError("worker_id must contain 1-128 characters")
    if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int):
        raise ValueError("lease_seconds must be an integer")
    if not 30 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 30 and 3600")

    now = datetime.now(UTC)
    db.execute(
        update(AgentJob)
        .where(
            AgentJob.status == "running",
            AgentJob.lease_expires_at.is_not(None),
            AgentJob.lease_expires_at < now,
        )
        .values(
            status="failed",
            error_code="worker_lease_expired",
            completed_at=now,
            worker_id=None,
            lease_expires_at=None,
            updated_at=now,
        )
    )
    job = db.scalar(
        select(AgentJob)
        .where(
            AgentJob.status == "queued",
            AgentJob.attempts < AgentJob.max_attempts,
        )
        .order_by(AgentJob.created_at, AgentJob.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if job is None:
        db.flush()
        return None

    job.status = "running"
    job.worker_id = worker_id
    job.attempts += 1
    job.started_at = now
    job.lease_expires_at = now + timedelta(seconds=lease_seconds)
    job.updated_at = now
    db.flush()
    return job


def heartbeat_agent_job(
    db: Session,
    *,
    job_id: UUID,
    worker_id: str,
    lease_seconds: int,
) -> bool:
    """Extend a lease and return false when cancellation or access loss is observed."""
    job = db.scalar(
        select(AgentJob).where(AgentJob.id == job_id).with_for_update()
    )
    if job is None or job.status != "running" or job.worker_id != worker_id:
        return False
    now = datetime.now(UTC)
    if job.cancel_requested_at is not None:
        return False
    try:
        require_workspace_role(
            db,
            user_id=job.requested_by_user_id,
            workspace_id=job.workspace_id,
            allowed_roles=RESEARCH_ROLES,
        )
    except (WorkspaceNotFound, WorkspacePermissionDenied):
        job.cancel_requested_at = now
        job.updated_at = now
        db.flush()
        return False

    job.lease_expires_at = now + timedelta(seconds=lease_seconds)
    job.updated_at = now
    db.flush()
    return True


def cancel_claimed_agent_job(
    db: Session,
    *,
    job_id: UUID,
    worker_id: str,
) -> None:
    """Finish a cooperatively cancelled running job without storing model output."""
    job = db.scalar(
        select(AgentJob).where(AgentJob.id == job_id).with_for_update()
    )
    if job is None or job.status != "running" or job.worker_id != worker_id:
        return
    job.status = "cancelled"
    job.completed_at = datetime.now(UTC)
    job.worker_id = None
    job.lease_expires_at = None
    job.updated_at = datetime.now(UTC)
    db.flush()


def complete_agent_job(
    db: Session,
    *,
    job_id: UUID,
    worker_id: str,
    result: dict[str, object],
) -> None:
    """Atomically store the final result and assistant transcript message."""
    job = db.scalar(
        select(AgentJob).where(AgentJob.id == job_id).with_for_update()
    )
    if job is None or job.status != "running" or job.worker_id != worker_id:
        return
    now = datetime.now(UTC)
    if job.cancel_requested_at is not None:
        job.status = "cancelled"
        job.completed_at = now
        job.worker_id = None
        job.lease_expires_at = None
        job.updated_at = now
        db.flush()
        return

    try:
        require_workspace_role(
            db,
            user_id=job.requested_by_user_id,
            workspace_id=job.workspace_id,
            allowed_roles=RESEARCH_ROLES,
        )
    except (WorkspaceNotFound, WorkspacePermissionDenied):
        job.status = "failed"
        job.error_code = "workspace_access_revoked"
        job.completed_at = now
        job.worker_id = None
        job.lease_expires_at = None
        job.updated_at = now
        db.flush()
        return

    session = db.scalar(
        select(AgentSession)
        .where(
            AgentSession.id == job.session_id,
            AgentSession.workspace_id == job.workspace_id,
        )
        .with_for_update()
    )
    if session is None:
        job.status = "failed"
        job.error_code = "session_unavailable"
        job.completed_at = now
        job.worker_id = None
        job.lease_expires_at = None
        job.updated_at = now
        db.flush()
        return

    latest_sequence = db.scalar(
        select(func.coalesce(func.max(AgentMessage.sequence_number), 0)).where(
            AgentMessage.session_id == job.session_id,
            AgentMessage.workspace_id == job.workspace_id,
        )
    ) or 0
    summary = result.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("agent execution result requires a non-empty summary")

    db.add(
        AgentMessage(
            session_id=job.session_id,
            workspace_id=job.workspace_id,
            speaker="assistant",
            sequence_number=int(latest_sequence) + 1,
            content=summary[:20_000],
        )
    )
    session.updated_at = now
    job.status = "succeeded"
    job.result = result
    job.completed_at = now
    job.worker_id = None
    job.lease_expires_at = None
    job.updated_at = now
    db.flush()


def fail_agent_job(
    db: Session,
    *,
    job_id: UUID,
    worker_id: str,
    error_code: str,
) -> None:
    """Persist a safe error category without exposing provider or host error messages."""
    job = db.scalar(
        select(AgentJob).where(AgentJob.id == job_id).with_for_update()
    )
    if job is None or job.status != "running" or job.worker_id != worker_id:
        return
    safe_code = "".join(char for char in error_code if char.isalnum() or char in "_-")[:80]
    job.status = "failed"
    job.error_code = safe_code or "agent_execution_failed"
    job.completed_at = datetime.now(UTC)
    job.worker_id = None
    job.lease_expires_at = None
    job.updated_at = datetime.now(UTC)
    db.flush()
