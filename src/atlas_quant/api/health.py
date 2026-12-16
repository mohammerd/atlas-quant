"""Public process-liveness and dependency-readiness endpoints."""
from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import Engine

from atlas_quant import __version__
from atlas_quant.api.database import check_database_connection

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/health", tags=["health"])


class LivenessResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: str = "atlas-api"
    version: str = __version__


class ReadinessResponse(BaseModel):
    status: Literal["ready"] = "ready"
    database: Literal["connected"] = "connected"


@router.get("/live", response_model=LivenessResponse)
def liveness() -> LivenessResponse:
    """Confirm the process can answer HTTP requests; no database required."""
    return LivenessResponse()


@router.get("/ready", response_model=ReadinessResponse)
def readiness(request: Request) -> ReadinessResponse:
    """Confirm the configured database can execute a trivial read query."""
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
    return ReadinessResponse()
