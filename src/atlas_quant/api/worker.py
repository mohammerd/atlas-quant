"""Leased database worker for bounded Atlas agent executions."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from decimal import Decimal
from enum import Enum
import json
import logging
from threading import Event, Lock, Thread
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from atlas_quant.agents.contracts import AgentExecution, AgentRequest
from atlas_quant.agents.runtime import AgentExecutionCancelled, AgentRuntime
from atlas_quant.agents.providers.openai_compatible import AgentProviderError
from atlas_quant.api.agent_job_store import (
    cancel_claimed_agent_job,
    claim_next_agent_job,
    complete_agent_job,
    fail_agent_job,
    heartbeat_agent_job,
)

logger = logging.getLogger(__name__)
RuntimeFactory = Callable[[UUID], AgentRuntime]
WorkspaceContextFactory = Callable[[UUID, UUID], AbstractContextManager[None]]


def _json_value(value: object) -> object:
    """Convert trusted execution output to finite JSON without serialising host objects."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def execution_payload(execution: AgentExecution) -> dict[str, object]:
    """Produce a bounded, JSON-safe summary; never persist model reasoning traces."""
    payload = {
        "request_id": execution.request_id,
        "agent": execution.agent.value,
        "summary": execution.summary,
        "tool_results": [
            {
                "tool_name": item.tool_name,
                "effect": item.effect.value,
                "output": _json_value(item.output),
            }
            for item in execution.tool_results
        ],
        "evidence": [
            {
                "kind": item.kind,
                "identifier": item.identifier,
                "source": item.source,
                "observed_at": item.observed_at.isoformat() if item.observed_at else None,
                "sha256": item.sha256,
            }
            for item in execution.evidence
        ],
    }
    encoded = json.dumps(payload, allow_nan=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 1_000_000:
        raise ValueError("agent result exceeded the 1 MB persistence limit")
    return json.loads(encoded)


class AgentJobWorker:
    """Claims durable jobs and executes them using a trusted workspace runtime factory.

    Each job gets one attempt. An expired lease fails rather than replaying a potentially
    non-idempotent research or paper-simulation operation.
    """

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        runtime_factory: RuntimeFactory,
        worker_id: str | None = None,
        lease_seconds: int = 300,
        heartbeat_interval_seconds: float | None = None,
        workspace_context_factory: WorkspaceContextFactory | None = None,
    ) -> None:
        if not callable(runtime_factory):
            raise TypeError("runtime_factory must be callable")
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool):
            raise ValueError("lease_seconds must be an integer")
        if not 30 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 30 and 3600")
        selected_worker_id = worker_id or f"atlas-worker-{uuid4().hex}"
        if not isinstance(selected_worker_id, str) or not selected_worker_id.strip():
            raise ValueError("worker_id must be non-empty")
        if len(selected_worker_id) > 128:
            raise ValueError("worker_id must not exceed 128 characters")
        interval = min(30.0, lease_seconds / 3) if heartbeat_interval_seconds is None else heartbeat_interval_seconds
        if (
            not isinstance(interval, (int, float))
            or isinstance(interval, bool)
            or not 0.01 <= interval <= 30
        ):
            raise ValueError("heartbeat_interval_seconds must be between 0.01 and 30")
        if workspace_context_factory is not None and not callable(workspace_context_factory):
            raise TypeError("workspace_context_factory must be callable")
        self._session_factory = session_factory
        self._runtime_factory = runtime_factory
        self._workspace_context_factory = workspace_context_factory
        self._worker_id = selected_worker_id
        self._lease_seconds = lease_seconds
        self._heartbeat_interval_seconds = float(interval)

    @property
    def worker_id(self) -> str:
        return self._worker_id

    def run_once(self) -> bool:
        """Execute one job, returning false when the durable queue is empty."""
        with self._session_factory() as db:
            job = claim_next_agent_job(
                db,
                worker_id=self._worker_id,
                lease_seconds=self._lease_seconds,
            )
            if job is None:
                db.commit()
                return False
            job_id = job.id
            workspace_id = job.workspace_id
            role = job.role
            task = job.task
            context = dict(job.context)
            request_id = str(job.id)
            db.commit()

        heartbeat_stop = Event()
        heartbeat_lost = Event()
        heartbeat_lock = Lock()

        def renew_lease() -> bool:
            if heartbeat_lost.is_set():
                return False
            try:
                with heartbeat_lock:
                    with self._session_factory() as heartbeat_db:
                        proceed = heartbeat_agent_job(
                            heartbeat_db,
                            job_id=job_id,
                            worker_id=self._worker_id,
                            lease_seconds=self._lease_seconds,
                        )
                        heartbeat_db.commit()
                if not proceed:
                    heartbeat_lost.set()
                return proceed
            except Exception as exc:
                logger.warning(
                    "Atlas agent job %s lease heartbeat failed with %s",
                    job_id,
                    type(exc).__name__,
                )
                heartbeat_lost.set()
                return False

        def should_cancel() -> bool:
            return heartbeat_lost.is_set() or not renew_lease()

        def keep_lease_alive() -> None:
            while not heartbeat_stop.wait(self._heartbeat_interval_seconds):
                if not renew_lease():
                    return

        heartbeat_thread = Thread(
            target=keep_lease_alive,
            name=f"atlas-job-heartbeat-{job_id}",
            daemon=True,
        )
        heartbeat_thread.start()
        try:
            try:
                workspace_context = (
                    self._workspace_context_factory(workspace_id, job_id)
                    if self._workspace_context_factory is not None
                    else nullcontext()
                )
                with workspace_context:
                    runtime = self._runtime_factory(workspace_id)
                    if not isinstance(runtime, AgentRuntime):
                        raise TypeError("runtime factory did not return an AgentRuntime")
                    execution = runtime.execute(
                        role,
                        AgentRequest(request_id=request_id, task=task, context=context),
                        should_cancel=should_cancel,
                    )
                    if heartbeat_lost.is_set():
                        raise AgentExecutionCancelled("agent job lease or workspace access was lost")
                    payload = execution_payload(execution)
            finally:
                heartbeat_stop.set()
                heartbeat_thread.join(timeout=self._heartbeat_interval_seconds + 1)
        except AgentExecutionCancelled:
            with self._session_factory() as db:
                cancel_claimed_agent_job(db, job_id=job_id, worker_id=self._worker_id)
                db.commit()
            return True
        except Exception as exc:
            if isinstance(exc, AgentProviderError):
                # Provider adapters expose only fixed, sanitized diagnostics here.
                # Never log the underlying SDK exception, response body, or credentials.
                logger.warning(
                    "Atlas agent job %s failed: %s",
                    job_id,
                    str(exc)[:256],
                )
            else:
                logger.warning(
                    "Atlas agent job %s failed with %s",
                    job_id,
                    type(exc).__name__,
                )
            with self._session_factory() as db:
                fail_agent_job(
                    db,
                    job_id=job_id,
                    worker_id=self._worker_id,
                    error_code=type(exc).__name__,
                )
                db.commit()
            return True

        with self._session_factory() as db:
            complete_agent_job(
                db,
                job_id=job_id,
                worker_id=self._worker_id,
                result=payload,
            )
            db.commit()
        return True

    def run_forever(self, *, stop_event: Event, poll_interval_seconds: float = 0.5) -> None:
        """Poll until stopped; queue state and leases live in the database."""
        if not isinstance(stop_event, Event):
            raise TypeError("stop_event must be a threading.Event")
        if not 0.05 <= poll_interval_seconds <= 30:
            raise ValueError("poll_interval_seconds must be between 0.05 and 30")
        while not stop_event.is_set():
            if not self.run_once():
                stop_event.wait(poll_interval_seconds)
