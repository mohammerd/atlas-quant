from __future__ import annotations

from collections.abc import Sequence
import shutil
import time
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from atlas_quant.agents.contracts import AgentPlan, AgentRequest
from atlas_quant.agents.profiles import AgentProfile
from atlas_quant.agents.providers.openai_compatible import AgentProviderError
from atlas_quant.agents.registry import ToolRegistry
from atlas_quant.agents.runtime import AgentRuntime
from atlas_quant.api.agent_job_store import (
    enqueue_agent_job,
    get_agent_job,
    list_agent_jobs,
    request_agent_job_cancellation,
)
from atlas_quant.api.agent_session_store import create_agent_session
from atlas_quant.api.auth import AuthenticatedPrincipal
from atlas_quant.api.database import create_session_factory
from atlas_quant.api.main import create_app
from atlas_quant.api.models import AgentJob, AgentMessage, AgentWorkspaceState, Base, User
from atlas_quant.api.settings import Settings
from atlas_quant.api.worker import AgentJobWorker
from atlas_quant.api.workspace_state import WorkspaceStateStore
from atlas_quant.api.workspaces import WorkspaceNotFound, create_workspace


class StubProvider:
    def __init__(self, summary: str = "The requested research review is complete.") -> None:
        self.summary = summary

    def plan(
        self,
        *,
        profile: AgentProfile,
        request: AgentRequest,
        available_tools: Sequence[dict[str, str]],
    ) -> AgentPlan:
        return AgentPlan(summary=self.summary)


@pytest.fixture
def database(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'agent-jobs.sqlite3').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    yield engine, factory
    engine.dispose()


def create_owner_session(factory):
    with factory() as db:
        owner = User()
        db.add(owner)
        db.flush()
        workspace = create_workspace(db, owner_user_id=owner.id, name="Quant workspace")
        agent_session = create_agent_session(
            db,
            user_id=owner.id,
            workspace_id=workspace.id,
            role="research",
            title="Research session",
        )
        ids = owner.id, workspace.id, agent_session.id
        db.commit()
        return ids


def build_runtime(workspace_id):
    assert workspace_id is not None
    return AgentRuntime(provider=StubProvider(), tools=ToolRegistry())


def test_job_is_durable_and_worker_persists_final_transcript(database):
    _, factory = database
    owner_id, workspace_id, session_id = create_owner_session(factory)
    with factory() as db:
        job = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="Review the latest registered dataset.",
            context={"dataset_id": "btc-spot"},
        )
        job_id = job.id
        db.commit()

    worker = AgentJobWorker(
        session_factory=factory,
        runtime_factory=build_runtime,
        worker_id="test-worker",
    )
    assert worker.run_once() is True
    with factory() as db:
        saved = get_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            job_id=job_id,
        )
        messages = (
            db.query(AgentMessage)
            .filter(AgentMessage.session_id == session_id)
            .order_by(AgentMessage.sequence_number)
            .all()
        )
        assert saved.status == "succeeded"
        assert saved.attempts == 1
        assert saved.result is not None
        assert saved.result["summary"] == "The requested research review is complete."
        assert [(item.speaker, item.content) for item in messages] == [
            ("user", "Review the latest registered dataset."),
            ("assistant", "The requested research review is complete."),
        ]
        assert worker.run_once() is False


def test_worker_renews_lease_during_a_slow_provider_call(database):
    _, factory = database
    owner_id, workspace_id, session_id = create_owner_session(factory)
    with factory() as db:
        job = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="Wait for a deliberately slow provider response.",
        )
        job_id = job.id
        db.commit()

    class SlowProvider(StubProvider):
        lease_was_extended = False

        def plan(self, *, profile, request, available_tools):
            with factory() as db:
                before = db.get(AgentJob, UUID(request.request_id)).lease_expires_at
            time.sleep(0.2)
            with factory() as db:
                after = db.get(AgentJob, UUID(request.request_id)).lease_expires_at
            self.lease_was_extended = after > before
            return super().plan(
                profile=profile, request=request, available_tools=available_tools
            )

    provider = SlowProvider()
    worker = AgentJobWorker(
        session_factory=factory,
        runtime_factory=lambda workspace: AgentRuntime(
            provider=provider, tools=ToolRegistry()
        ),
        worker_id="heartbeat-test-worker",
        lease_seconds=30,
        heartbeat_interval_seconds=0.05,
    )

    assert worker.run_once() is True
    assert provider.lease_was_extended is True
    with factory() as db:
        assert db.get(AgentJob, job_id).status == "succeeded"


def test_queued_job_can_be_cancelled_and_is_never_claimed(database):
    _, factory = database
    owner_id, workspace_id, session_id = create_owner_session(factory)
    with factory() as db:
        job = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="Run an experiment.",
        )
        job_id = job.id
        cancelled = request_agent_job_cancellation(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            job_id=job_id,
        )
        db.commit()
        assert cancelled.status == "cancelled"

    worker = AgentJobWorker(
        session_factory=factory,
        runtime_factory=build_runtime,
        worker_id="cancel-test-worker",
    )
    assert worker.run_once() is False
    with factory() as db:
        assert db.get(AgentJob, job_id).status == "cancelled"


def test_job_history_is_workspace_scoped_filterable_and_bounded(database):
    _, factory = database
    owner_id, workspace_id, session_id = create_owner_session(factory)
    with factory() as db:
        first = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="First research task.",
        )
        second = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="Second research task.",
        )
        db.commit()

    with factory() as db:
        records = list_agent_jobs(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            limit=10,
        )
        assert {item.id for item in records} == {first.id, second.id}
        assert records[0].created_at >= records[1].created_at
        assert list_agent_jobs(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=UUID(int=0),
        ) == []
        with pytest.raises(ValueError, match="between 1 and 100"):
            list_agent_jobs(
                db,
                user_id=owner_id,
                workspace_id=workspace_id,
                limit=101,
            )


def test_non_member_cannot_read_another_workspaces_job(database):
    _, factory = database
    owner_id, workspace_id, session_id = create_owner_session(factory)
    with factory() as db:
        job = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="Inspect portfolio evidence.",
        )
        job_id = job.id
        outsider = User()
        db.add(outsider)
        db.flush()
        outsider_id = outsider.id
        db.commit()

    with factory() as db:
        with pytest.raises(WorkspaceNotFound):
            get_agent_job(
                db,
                user_id=outsider_id,
                workspace_id=workspace_id,
                job_id=job_id,
            )


def test_worker_records_safe_failure_category(database):
    _, factory = database
    owner_id, workspace_id, session_id = create_owner_session(factory)
    with factory() as db:
        job = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="Test a provider outage.",
        )
        job_id = job.id
        db.commit()

    def broken_runtime(workspace_id):
        raise RuntimeError("private provider response with sensitive content")

    worker = AgentJobWorker(
        session_factory=factory,
        runtime_factory=broken_runtime,
        worker_id="failure-worker",
    )
    assert worker.run_once() is True
    with factory() as db:
        failed = db.get(AgentJob, job_id)
        assert failed.status == "failed"
        assert failed.error_code == "RuntimeError"
        assert failed.result is None


def test_job_http_endpoints_require_principal_and_enforce_workspace_scope(tmp_path):
    database_path = tmp_path / "http-agent-jobs.sqlite3"
    app = create_app(
        Settings(
            environment="test",
            database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
        )
    )
    Base.metadata.create_all(app.state.database_engine)
    with app.state.session_factory() as db:
        owner = User()
        db.add(owner)
        db.flush()
        workspace = create_workspace(db, owner_user_id=owner.id, name="HTTP workspace")
        agent_session = create_agent_session(
            db,
            user_id=owner.id,
            workspace_id=workspace.id,
            role="research",
        )
        owner_id, workspace_id, session_id = owner.id, workspace.id, agent_session.id
        db.commit()

    @app.middleware("http")
    async def test_identity_adapter(request, call_next):
        if request.headers.get("x-test-auth") == "trusted-test-principal":
            request.state.atlas_principal = AuthenticatedPrincipal(
                user_id=owner_id,
                identity_provider="test",
                subject="test-owner",
            )
        return await call_next(request)

    path = f"/api/v1/workspaces/{workspace_id}/agent-jobs"
    with TestClient(app) as client:
        assert client.post(
            path,
            json={"session_id": str(session_id), "task": "Run a check."},
        ).status_code == 401
        created = client.post(
            path,
            headers={"x-test-auth": "trusted-test-principal"},
            json={"session_id": str(session_id), "task": "Run a check."},
        )
        assert created.status_code == 202
        job_id = created.json()["id"]
        history = client.get(
            path,
            headers={"x-test-auth": "trusted-test-principal"},
        )
        assert history.status_code == 200
        assert len(history.json()["jobs"]) == 1
        assert history.json()["jobs"][0]["id"] == job_id
        assert client.get(
            f"{path}/{job_id}",
            headers={"x-test-auth": "trusted-test-principal"},
        ).status_code == 200
        cancelled = client.post(
            f"{path}/{job_id}/cancel",
            headers={"x-test-auth": "trusted-test-principal"},
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"


def test_expired_worker_lease_fails_job_without_automatic_replay(database):
    from datetime import UTC, datetime, timedelta

    from atlas_quant.api.agent_job_store import claim_next_agent_job

    _, factory = database
    owner_id, workspace_id, session_id = create_owner_session(factory)
    with factory() as db:
        job = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="Run one bounded research job.",
        )
        job_id = job.id
        claimed = claim_next_agent_job(
            db,
            worker_id="worker-that-will-die",
            lease_seconds=30,
        )
        assert claimed is not None
        assert claimed.id == job_id
        claimed.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()

    with factory() as db:
        assert claim_next_agent_job(
            db,
            worker_id="replacement-worker",
            lease_seconds=30,
        ) is None
        db.commit()

    with factory() as db:
        expired = db.get(AgentJob, job_id)
        assert expired.status == "failed"
        assert expired.error_code == "worker_lease_expired"
        assert expired.attempts == 1

def test_worker_restores_and_persists_workspace_state_across_jobs(database, tmp_path):
    engine, factory = database
    owner_id, workspace_id, session_id = create_owner_session(factory)
    workspace_root = tmp_path / "worker-workspaces"
    workspace_root.mkdir()
    workspace_store = WorkspaceStateStore(engine, workspace_root)

    with factory() as db:
        job = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="Write a durable workspace artifact.",
        )
        job_id = job.id
        db.commit()

    def runtime_factory(selected_workspace_id):
        assert selected_workspace_id == workspace_id
        workspace_dir = workspace_root / str(selected_workspace_id)
        artifact = workspace_dir / "state" / "runs" / "completed.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text('{"durable":true}', encoding="utf-8")
        return build_runtime(selected_workspace_id)

    worker = AgentJobWorker(
        session_factory=factory,
        runtime_factory=runtime_factory,
        workspace_context_factory=workspace_store.guard,
        worker_id="workspace-state-test-worker",
    )
    assert worker.run_once() is True

    workspace_dir = workspace_root / str(workspace_id)
    artifact = workspace_dir / "state" / "runs" / "completed.json"
    assert artifact.read_text(encoding="utf-8") == '{"durable":true}'
    with factory() as db:
        saved_state = db.get(AgentWorkspaceState, workspace_id)
        saved_job = db.get(AgentJob, job_id)
        assert saved_state is not None
        assert saved_job is not None and saved_job.status == "succeeded"

    shutil.rmtree(workspace_dir)
    with workspace_store.guard(workspace_id, job_id):
        assert artifact.read_text(encoding="utf-8") == '{"durable":true}'


def test_worker_logs_only_the_sanitized_provider_failure_reason(database, caplog):
    _, factory = database
    owner_id, workspace_id, session_id = create_owner_session(factory)
    with factory() as db:
        job = enqueue_agent_job(
            db,
            user_id=owner_id,
            workspace_id=workspace_id,
            session_id=session_id,
            task="Test a provider sampling failure.",
        )
        job_id = job.id
        db.commit()

    class BrokenProvider:
        def plan(self, *, profile, request, available_tools):
            raise AgentProviderError("Tinker sampling request failed (HTTP 429)")

    worker = AgentJobWorker(
        session_factory=factory,
        runtime_factory=lambda workspace: AgentRuntime(
            provider=BrokenProvider(), tools=ToolRegistry()
        ),
        worker_id="provider-failure-worker",
    )

    with caplog.at_level("WARNING", logger="atlas_quant.api.worker"):
        assert worker.run_once() is True

    assert "Tinker sampling request failed (HTTP 429)" in caplog.text
    assert "private provider response" not in caplog.text
    with factory() as db:
        failed = db.get(AgentJob, job_id)
        assert failed.status == "failed"
        assert failed.error_code == "AgentProviderError"
