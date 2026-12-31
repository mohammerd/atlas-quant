"""Public process-liveness and dependency-readiness endpoints."""
from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from atlas_quant import __version__
from atlas_quant.api.database import check_database_connection

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/health", tags=["health"])

# Keep this in sync with the Alembic head. The matching test compares it with
# the migration graph so a new migration cannot silently leave readiness stale.
EXPECTED_SCHEMA_REVISION = "20261231_0014"


class LivenessResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: str = "atlas-api"
    version: str = __version__


class ReadinessResponse(BaseModel):
    status: Literal["ready"] = "ready"
    database: Literal["connected"] = "connected"
    schema: Literal["current"] = "current"


def _database_schema_is_current(engine: Engine) -> bool:
    """Return true only when the database is at the API's expected Alembic head."""
    try:
        with engine.connect() as connection:
            revisions = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalars().all()
    except SQLAlchemyError:
        return False
    return revisions == [EXPECTED_SCHEMA_REVISION]


@router.get("/live", response_model=LivenessResponse)
def liveness() -> LivenessResponse:
    """Confirm the process can answer HTTP requests; no database required."""
    return LivenessResponse()


@router.get("/ready", response_model=ReadinessResponse)
def readiness(request: Request) -> ReadinessResponse:
    """Confirm the database is reachable and its schema matches this API build."""
    engine: Engine | None = request.app.state.database_engine
    if engine is None:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "not_ready",
                "dependency": "database",
                "reason": "not_configured",
            },
        )
    if not check_database_connection(engine):
        logger.warning("Atlas API readiness check failed: database unavailable")
        raise HTTPException(
            status_code=503,
            detail={
                "status": "not_ready",
                "dependency": "database",
                "reason": "unavailable",
            },
        )
    if not _database_schema_is_current(engine):
        logger.warning(
            "Atlas API readiness check failed: database schema is not at revision %s",
            EXPECTED_SCHEMA_REVISION,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "status": "not_ready",
                "dependency": "schema",
                "reason": "migration_required",
                "expected_revision": EXPECTED_SCHEMA_REVISION,
            },
        )
    return ReadinessResponse()
