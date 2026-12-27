import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from atlas_quant.api.main import create_app
from atlas_quant.api.settings import Settings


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


def test_readiness_checks_configured_database(tmp_path):
    database_path = tmp_path / "api-health.sqlite3"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "connected"}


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
