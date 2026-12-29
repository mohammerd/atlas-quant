from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text

from atlas_quant.api.health import EXPECTED_SCHEMA_REVISION
from atlas_quant.api.main import create_app
from atlas_quant.api.settings import Settings


def _set_schema_revision(engine, revision: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE alembic_version "
                "(version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
            )
        )
        connection.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:revision)"),
            {"revision": revision},
        )


def test_expected_schema_revision_matches_alembic_head():
    migrations_dir = Path(__file__).resolve().parents[1] / "migrations"
    script_directory = ScriptDirectory(str(migrations_dir))

    assert script_directory.get_current_head() == EXPECTED_SCHEMA_REVISION


def test_liveness_does_not_depend_on_database():
    app = create_app(Settings(environment="test"))
    with TestClient(app) as client:
        response = client.get("/api/v1/health/live")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["service"] == "atlas-api"
    assert response.json()["version"]


def test_readiness_is_not_ready_without_database_configuration():
    app = create_app(Settings(environment="test"))
    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"] == {
        "status": "not_ready",
        "dependency": "database",
        "reason": "not_configured",
    }


def test_readiness_checks_configured_database_and_current_schema(tmp_path):
    database_path = tmp_path / "api-health.sqlite3"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
    )
    app = create_app(settings)
    _set_schema_revision(app.state.database_engine, EXPECTED_SCHEMA_REVISION)

    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "connected",
        "schema": "current",
    }


def test_readiness_fails_closed_when_database_schema_is_behind(tmp_path):
    database_path = tmp_path / "api-old-schema.sqlite3"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
    )
    app = create_app(settings)
    _set_schema_revision(app.state.database_engine, "20261227_0011")

    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"] == {
        "status": "not_ready",
        "dependency": "schema",
        "reason": "migration_required",
        "expected_revision": EXPECTED_SCHEMA_REVISION,
    }


def test_readiness_fails_closed_when_migration_table_is_missing(tmp_path):
    database_path = tmp_path / "api-no-migrations.sqlite3"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
    )
    app = create_app(settings)

    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"]["dependency"] == "schema"
    assert response.json()["detail"]["reason"] == "migration_required"


def test_readiness_fails_closed_when_database_is_unavailable(tmp_path):
    missing_path = tmp_path / "missing-directory" / "database.sqlite3"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{missing_path.as_posix()}",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == "unavailable"


def test_production_requires_postgresql():
    with pytest.raises(ValidationError, match="ATLAS_DATABASE_URL is required"):
        Settings(environment="production")


def test_cors_does_not_accept_wildcards():
    with pytest.raises(ValidationError, match="wildcards are forbidden"):
        Settings(environment="test", cors_origins=("*",))


def test_production_rejects_non_https_cors_origins():
    with pytest.raises(ValidationError, match="must use HTTPS"):
        Settings(
            environment="production",
            database_url="postgresql+psycopg://atlas:password@db.example/atlas",
            neon_auth_base_url="https://auth.example.com/neondb/auth",
            neon_auth_jwks_url=(
                "https://auth.example.com/neondb/auth/.well-known/jwks.json"
            ),
            allowed_user_emails="owner@example.com",
            exchange_encryption_key="42" * 32,
            cors_origins=("http://app.example",),
        )
