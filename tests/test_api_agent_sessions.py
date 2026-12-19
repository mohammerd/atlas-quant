from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from atlas_quant.api.agent_session_store import (
    append_completed_agent_turn,
    create_agent_session,
    get_agent_messages,
    get_agent_session,
    list_agent_sessions,
)
from atlas_quant.api.auth import AuthenticatedPrincipal
from atlas_quant.api.main import create_app
from atlas_quant.api.models import AgentMessage, Base, User, WorkspaceMembership, WorkspaceRole
from atlas_quant.api.settings import Settings
from atlas_quant.api.workspaces import (
    WorkspaceNotFound,
    WorkspacePermissionDenied,
    create_workspace,
)


@pytest.fixture
def db_session(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'agent-sessions.sqlite3').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
        db.rollback()
    engine.dispose()


def add_user(db: Session) -> User:
    user = User()
    db.add(user)
    db.flush()
    return user


def test_completed_turn_persists_and_is_readable_after_reopen(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'durable.sqlite3').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        owner = add_user(db)
        workspace = create_workspace(db, owner_user_id=owner.id, name="Research")
        record = create_agent_session(
            db,
            user_id=owner.id,
            workspace_id=workspace.id,
            role="quant",
            title="Trend hypothesis",
        )
        session_id, workspace_id, user_id = record.id, workspace.id, owner.id
        append_completed_agent_turn(
            db,
            user_id=user_id,
            workspace_id=workspace_id,
            session_id=session_id,
            user_content="Compare a 20/50 moving average.",
            assistant_content="The historical test should include fees and slippage.",
        )
        append_completed_agent_turn(
            db,
            user_id=user_id,
            workspace_id=workspace_id,
            session_id=session_id,
            user_content="Now compare the drawdown profile.",
            assistant_content="Compare peak-to-trough loss under the same assumptions.",
        )
        db.commit()

    with Session(engine) as reopened:
        record = get_agent_session(
            reopened,
            user_id=user_id,
            workspace_id=workspace_id,
            session_id=session_id,
        )
        messages, total = get_agent_messages(
            reopened,
            user_id=user_id,
            workspace_id=workspace_id,
            session_id=session_id,
        )
        assert record.title == "Trend hypothesis"
        assert total == 4
        assert [item.sequence_number for item in messages] == [1, 2, 3, 4]
        assert [(item.speaker, item.content) for item in messages] == [
            ("user", "Compare a 20/50 moving average."),
            ("assistant", "The historical test should include fees and slippage."),
            ("user", "Now compare the drawdown profile."),
            ("assistant", "Compare peak-to-trough loss under the same assumptions."),
        ]
    engine.dispose()


def test_workspace_membership_is_required_for_every_session_read(db_session):
    owner = add_user(db_session)
    outsider = add_user(db_session)
    workspace = create_workspace(db_session, owner_user_id=owner.id, name="Private")
    record = create_agent_session(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        role="scout",
    )

    with pytest.raises(WorkspaceNotFound):
        list_agent_sessions(db_session, user_id=outsider.id, workspace_id=workspace.id)
    with pytest.raises(WorkspaceNotFound):
        get_agent_session(
            db_session,
            user_id=owner.id,
            workspace_id=uuid4(),
            session_id=record.id,
        )


def test_viewer_can_read_but_cannot_create_or_append_turn(db_session):
    owner = add_user(db_session)
    viewer = add_user(db_session)
    workspace = create_workspace(db_session, owner_user_id=owner.id, name="Shared")
    db_session.add(
        WorkspaceMembership(
            user_id=viewer.id,
            workspace_id=workspace.id,
            role=WorkspaceRole.VIEWER.value,
        )
    )
    db_session.flush()
    record = create_agent_session(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        role="research",
    )

    assert list_agent_sessions(
        db_session,
        user_id=viewer.id,
        workspace_id=workspace.id,
    ) == [record]
    with pytest.raises(WorkspacePermissionDenied):
        create_agent_session(
            db_session,
            user_id=viewer.id,
            workspace_id=workspace.id,
            role="research",
        )
    with pytest.raises(WorkspacePermissionDenied):
        append_completed_agent_turn(
            db_session,
            user_id=viewer.id,
            workspace_id=workspace.id,
            session_id=record.id,
            user_content="Can I run this?",
            assistant_content="Not with viewer permissions.",
        )


def test_revoked_membership_cannot_read_existing_session(db_session):
    owner = add_user(db_session)
    workspace = create_workspace(db_session, owner_user_id=owner.id, name="Revocable")
    record = create_agent_session(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        role="audit",
    )
    membership = db_session.get(
        WorkspaceMembership,
        {"user_id": owner.id, "workspace_id": workspace.id},
    )
    assert membership is not None
    membership.revoked_at = datetime.now(UTC)
    db_session.flush()

    with pytest.raises(WorkspaceNotFound):
        get_agent_session(
            db_session,
            user_id=owner.id,
            workspace_id=workspace.id,
            session_id=record.id,
        )


def test_invalid_role_title_and_message_size_fail_closed(db_session):
    owner = add_user(db_session)
    workspace = create_workspace(db_session, owner_user_id=owner.id, name="Validation")
    with pytest.raises(ValueError, match="supported Atlas agent"):
        create_agent_session(
            db_session,
            user_id=owner.id,
            workspace_id=workspace.id,
            role="root",
        )
    with pytest.raises(ValueError, match="1-120"):
        create_agent_session(
            db_session,
            user_id=owner.id,
            workspace_id=workspace.id,
            role="research",
            title=" " * 3,
        )

    record = create_agent_session(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        role="research",
    )
    with pytest.raises(ValueError, match="1-20,000"):
        append_completed_agent_turn(
            db_session,
            user_id=owner.id,
            workspace_id=workspace.id,
            session_id=record.id,
            user_content="question",
            assistant_content="x" * 20_001,
        )
    assert db_session.query(AgentMessage).count() == 0


def test_session_endpoints_require_principal_and_scope_to_workspace(tmp_path):
    database_path = tmp_path / "http-agent-sessions.sqlite3"
    app = create_app(
        Settings(
            environment="test",
            database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
        )
    )
    Base.metadata.create_all(app.state.database_engine)
    with app.state.session_factory() as db:
        owner = add_user(db)
        workspace = create_workspace(db, owner_user_id=owner.id, name="HTTP workspace")
        owner_id, workspace_id = owner.id, workspace.id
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

    path = f"/api/v1/workspaces/{workspace_id}/agent-sessions"
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        created = client.post(
            path,
            headers={"x-test-auth": "trusted-test-principal"},
            json={"role": "quant", "title": "API session"},
        )
        assert created.status_code == 201
        session_id = created.json()["id"]
        listed = client.get(path, headers={"x-test-auth": "trusted-test-principal"})
        assert listed.status_code == 200
        assert len(listed.json()["sessions"]) == 1
        detail = client.get(
            f"{path}/{session_id}",
            headers={"x-test-auth": "trusted-test-principal"},
        )
        assert detail.status_code == 200
        assert detail.json()["message_count"] == 0
        assert client.get(
            f"/api/v1/workspaces/{uuid4()}/agent-sessions",
            headers={"x-test-auth": "trusted-test-principal"},
        ).status_code == 404
