from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas_quant.api import auth as auth_module
from atlas_quant.api.main import create_app
from atlas_quant.api.models import Base, User, UserIdentity, Workspace
from atlas_quant.api.settings import Settings


class FakeVerifier:
    def __init__(self, claims: dict[str, object] | None = None, *, invalid: bool = False):
        self.claims = claims or {}
        self.invalid = invalid

    def verify(self, token: str) -> dict[str, object]:
        if self.invalid or token != "valid-token":
            raise auth_module.InvalidAccessToken
        return self.claims


@pytest.fixture
def api_app(tmp_path):
    database_path = tmp_path / "atlas-auth.sqlite3"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
        allowed_user_emails="owner@example.com",
    )
    app = create_app(settings)
    Base.metadata.create_all(app.state.database_engine)
    return app


def test_missing_bearer_token_is_rejected(api_app):
    with TestClient(api_app) as client:
        response = client.get("/api/v1/me")
    assert response.status_code == 401


def test_invalid_bearer_token_is_rejected(api_app):
    api_app.state.neon_auth_verifier = FakeVerifier(invalid=True)
    with TestClient(api_app) as client:
        response = client.get(
            "/api/v1/me",
            headers={"Authorization": "Bearer invalid-token"},
        )
    assert response.status_code == 401


def test_verified_allowlisted_user_is_provisioned_with_default_workspace(api_app, monkeypatch):
    subject = uuid4()
    api_app.state.neon_auth_verifier = FakeVerifier(
        {"sub": str(subject), "iss": "https://auth.example.com"}
    )
    monkeypatch.setattr(
        auth_module,
        "_load_neon_auth_user",
        lambda _session, candidate: {
            "email": "Owner@example.com",
            "name": "Atlas Owner",
            "email_verified": True,
            "banned": False,
        }
        if candidate == subject
        else None,
    )

    with TestClient(api_app) as client:
        first = client.get("/api/v1/me", headers={"Authorization": "Bearer valid-token"})
        second = client.get("/api/v1/me", headers={"Authorization": "Bearer valid-token"})

    assert first.status_code == 200
    assert first.json()["email"] == "owner@example.com"
    assert first.json()["display_name"] == "Atlas Owner"
    assert len(first.json()["workspaces"]) == 1
    assert first.json()["workspaces"][0]["name"] == "Atlas Quant"
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert len(second.json()["workspaces"]) == 1

    with Session(api_app.state.database_engine) as session:
        assert len(session.scalars(select(User)).all()) == 1
        assert len(session.scalars(select(UserIdentity)).all()) == 1
        assert len(session.scalars(select(Workspace)).all()) == 1


@pytest.mark.parametrize(
    ("auth_user", "expected_status"),
    [
        (
            {
                "email": "owner@example.com",
                "name": "Owner",
                "email_verified": False,
                "banned": False,
            },
            403,
        ),
        (
            {
                "email": "someone-else@example.com",
                "name": "Other",
                "email_verified": True,
                "banned": False,
            },
            403,
        ),
        (
            {
                "email": "owner@example.com",
                "name": "Owner",
                "email_verified": True,
                "banned": True,
            },
            403,
        ),
    ],
)
def test_unverified_banned_or_unapproved_accounts_are_rejected(
    api_app, monkeypatch, auth_user, expected_status
):
    subject = uuid4()
    api_app.state.neon_auth_verifier = FakeVerifier({"sub": str(subject)})
    monkeypatch.setattr(
        auth_module,
        "_load_neon_auth_user",
        lambda _session, candidate: auth_user if candidate == subject else None,
    )

    with TestClient(api_app) as client:
        response = client.get("/api/v1/me", headers={"Authorization": "Bearer valid-token"})

    assert response.status_code == expected_status
    with Session(api_app.state.database_engine) as session:
        assert session.scalars(select(User)).all() == []


def test_production_requires_neon_auth_and_an_admission_policy():
    with pytest.raises(ValueError, match="NEON_AUTH_BASE_URL"):
        Settings(
            environment="production",
            database_url="postgresql+psycopg://atlas:password@db.example/atlas",
        )

    with pytest.raises(ValueError, match="ATLAS_ALLOWED_USER_EMAILS"):
        Settings(
            environment="production",
            database_url="postgresql+psycopg://atlas:password@db.example/atlas",
            neon_auth_base_url="https://auth.example.com/neondb/auth",
            neon_auth_jwks_url="https://auth.example.com/neondb/auth/.well-known/jwks.json",
            exchange_encryption_key="42" * 32,
        )


def test_open_registration_accepts_any_verified_email_and_creates_private_workspace(
    api_app, monkeypatch
):
    api_app.state.settings.open_registration = True
    subject = uuid4()
    api_app.state.neon_auth_verifier = FakeVerifier(
        {"sub": str(subject), "iss": "https://auth.example.com"}
    )
    monkeypatch.setattr(
        auth_module,
        "_load_neon_auth_user",
        lambda _session, candidate: {
            "email": "new-researcher@example.com",
            "name": "New Researcher",
            "email_verified": True,
            "banned": False,
        }
        if candidate == subject
        else None,
    )

    with TestClient(api_app) as client:
        response = client.get(
            "/api/v1/me",
            headers={"Authorization": "Bearer valid-token"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["email"] == "new-researcher@example.com"
    assert len(body["workspaces"]) == 1
    assert body["workspaces"][0]["name"] == "Atlas Quant"
    assert body["workspaces"][0]["role"] == "owner"

    with Session(api_app.state.database_engine) as session:
        users = session.scalars(select(User)).all()
        identities = session.scalars(select(UserIdentity)).all()
        workspaces = session.scalars(select(Workspace)).all()
        assert len(users) == len(identities) == len(workspaces) == 1
        assert workspaces[0].created_by_user_id == users[0].id


def test_production_allows_open_registration_only_when_explicitly_enabled():
    settings = Settings(
        environment="production",
        database_url="postgresql+psycopg://atlas:password@db.example/atlas",
        neon_auth_base_url="https://auth.example.com/neondb/auth",
        neon_auth_jwks_url="https://auth.example.com/neondb/auth/.well-known/jwks.json",
        exchange_encryption_key="42" * 32,
        open_registration=True,
    )

    assert settings.open_registration is True
    assert settings.allowed_user_email_set == frozenset()
