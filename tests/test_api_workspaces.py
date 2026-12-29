from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from atlas_quant.api.auth import resolve_verified_identity
from atlas_quant.api.models import (
    Base,
    User,
    UserIdentity,
    WorkspaceMembership,
    WorkspaceRole,
)
from atlas_quant.api.workspaces import (
    ADMIN_ROLES,
    READ_ROLES,
    RESEARCH_ROLES,
    WorkspaceNotFound,
    WorkspacePermissionDenied,
    create_workspace,
    require_workspace_role,
)


@pytest.fixture
def session(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'identity-workspaces.sqlite3').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
        db.rollback()
    engine.dispose()


def add_user(session: Session, *, active: bool = True) -> User:
    user = User(is_active=active)
    session.add(user)
    session.flush()
    return user


def test_workspace_creator_receives_owner_membership_in_same_session(session):
    owner = add_user(session)
    workspace = create_workspace(session, owner_user_id=owner.id, name="Research desk")

    membership = require_workspace_role(
        session,
        user_id=owner.id,
        workspace_id=workspace.id,
        allowed_roles=ADMIN_ROLES,
    )
    assert workspace.name == "Research desk"
    assert membership.role == WorkspaceRole.OWNER.value
    assert workspace.created_by_user_id == owner.id


def test_workspace_name_is_normalized_and_validated(session):
    owner = add_user(session)
    workspace = create_workspace(session, owner_user_id=owner.id, name="  Atlas Lab  ")

    assert workspace.name == "Atlas Lab"
    with pytest.raises(ValueError, match="1-120"):
        create_workspace(session, owner_user_id=owner.id, name="   ")


def test_disabled_or_missing_user_cannot_create_workspace(session):
    disabled = add_user(session, active=False)
    with pytest.raises(WorkspaceNotFound):
        create_workspace(session, owner_user_id=disabled.id, name="No access")
    with pytest.raises(WorkspaceNotFound):
        create_workspace(session, owner_user_id=uuid4(), name="No user")


def test_workspace_roles_allow_only_their_assigned_capabilities(session):
    owner = add_user(session)
    researcher = add_user(session)
    viewer = add_user(session)
    workspace = create_workspace(session, owner_user_id=owner.id, name="Team")
    session.add_all([
        WorkspaceMembership(
            user_id=researcher.id,
            workspace_id=workspace.id,
            role=WorkspaceRole.RESEARCHER.value,
        ),
        WorkspaceMembership(
            user_id=viewer.id,
            workspace_id=workspace.id,
            role=WorkspaceRole.VIEWER.value,
        ),
    ])
    session.flush()

    assert require_workspace_role(
        session,
        user_id=researcher.id,
        workspace_id=workspace.id,
        allowed_roles=RESEARCH_ROLES,
    ).role == WorkspaceRole.RESEARCHER.value
    assert require_workspace_role(
        session,
        user_id=viewer.id,
        workspace_id=workspace.id,
        allowed_roles=READ_ROLES,
    ).role == WorkspaceRole.VIEWER.value
    with pytest.raises(WorkspacePermissionDenied):
        require_workspace_role(
            session,
            user_id=viewer.id,
            workspace_id=workspace.id,
            allowed_roles=ADMIN_ROLES,
        )


def test_revoked_membership_and_nonmember_are_not_disclosed(session):
    owner = add_user(session)
    outsider = add_user(session)
    workspace = create_workspace(session, owner_user_id=owner.id, name="Private")
    membership = require_workspace_role(
        session,
        user_id=owner.id,
        workspace_id=workspace.id,
        allowed_roles=READ_ROLES,
    )
    membership.revoked_at = datetime.now(UTC)
    session.flush()

    for user_id in (owner.id, outsider.id):
        with pytest.raises(WorkspaceNotFound):
            require_workspace_role(
                session,
                user_id=user_id,
                workspace_id=workspace.id,
                allowed_roles=READ_ROLES,
            )


def test_verified_identity_must_be_pre_registered_and_user_active(session):
    active = add_user(session)
    disabled = add_user(session, active=False)
    session.add_all([
        UserIdentity(
            user_id=active.id,
            provider="https://identity.example",
            subject="subject-active",
        ),
        UserIdentity(
            user_id=disabled.id,
            provider="https://identity.example",
            subject="subject-disabled",
        ),
    ])
    session.flush()

    principal = resolve_verified_identity(
        session,
        identity_provider="https://identity.example",
        subject="subject-active",
    )
    assert principal is not None
    assert principal.user_id == active.id
    assert resolve_verified_identity(
        session,
        identity_provider="https://identity.example",
        subject="unknown",
    ) is None
    assert resolve_verified_identity(
        session,
        identity_provider="https://identity.example",
        subject="subject-disabled",
    ) is None


def test_external_identity_subject_is_unique_per_provider(session):
    first = add_user(session)
    second = add_user(session)
    session.add(UserIdentity(user_id=first.id, provider="issuer", subject="same-subject"))
    session.flush()
    session.add(UserIdentity(user_id=second.id, provider="issuer", subject="same-subject"))

    with pytest.raises(IntegrityError):
        session.flush()


def test_alembic_initial_migration_upgrades_and_downgrades_sqlite(tmp_path, monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    database_path = tmp_path / "migration-test.sqlite3"
    database_url = f"sqlite+pysqlite:///{database_path.as_posix()}"
    monkeypatch.setenv("ATLAS_DATABASE_URL", database_url)
    config = Config("alembic.ini")

    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        table_names = set(inspect(engine).get_table_names())
        assert {
            "users",
            "user_identities",
            "workspaces",
            "workspace_memberships",
            "agent_sessions",
            "agent_messages",
            "agent_jobs",
            "daily_account_baselines",
            "exchange_account_snapshots",
            "alembic_version",
        }.issubset(table_names)
        message_columns = {column["name"] for column in inspect(engine).get_columns("agent_messages")}
        assert "sequence_number" in message_columns
    finally:
        engine.dispose()

    command.downgrade(config, "base")
    engine = create_engine(database_url)
    try:
        assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    finally:
        engine.dispose()
