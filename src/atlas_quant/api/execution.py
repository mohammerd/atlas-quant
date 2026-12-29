"""Authenticated monitoring and operator controls for live execution."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from atlas_quant.api.auth import AuthenticatedPrincipal, require_authenticated_principal
from atlas_quant.api.database import get_session
from atlas_quant.api.daily_account_baselines import _baseline_hash
from atlas_quant.api.exchange_connections import (
    _build_testnet_risk_valuation_evidence,
    _clients_for,
    _decrypt_connection,
    _encryption_key,
    _read_account_snapshot,
    _spot_symbol_universe_from_snapshot,
    _verify_exchange_permissions,
)
from atlas_quant.api.models import (
    StoredDailyAccountBaseline,
    StoredExchangeAccountSnapshot,
    StoredExchangeConnection,
    StoredExecutionHalt,
    StoredExecutionOrder,
    StoredExecutionSession,
)
from atlas_quant.api.settings import Settings
from atlas_quant.api.workspaces import (
    ADMIN_ROLES,
    WorkspaceNotFound,
    WorkspacePermissionDenied,
    require_workspace_role,
)
from atlas_quant.execution.binance_readonly import BinanceReadOnlyError, BinanceSpotClient
from atlas_quant.execution.postgres_repository import PostgreSQLExecutionRepository
from atlas_quant.execution.service import ExecutionService

router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}/execution",
    tags=["execution"],
)



class ExecutionSessionStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection_id: UUID
    exclusive_atlas_control: bool = False


class ExecutionSessionCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("reason must not be blank")
        return normalized


def _session_payload(record: StoredExecutionSession) -> dict[str, object]:
    blockers = [
        "utc_daily_account_history_not_qualified_for_autonomous_execution",
        "fresh_session_balance_reconciliation_required_for_each_testnet_order",
    ] if record.status == "active" else []
    return {
        "id": str(record.id),
        "connection_id": str(record.connection_id),
        "exchange": record.exchange,
        "environment": record.environment,
        "quote_currency": record.quote_currency,
        "baseline_equity": record.baseline_equity,
        "peak_equity": record.peak_equity,
        "started_at": record.started_at.isoformat(),
        "status": record.status,
        "ended_at": record.ended_at.isoformat() if record.ended_at else None,
        "execution_ready": False,
        "order_submission_route_enabled": True,
        "readiness_blockers": blockers,
    }


def _session_snapshot_hash(workspace_id, connection_id, exchange, captured_at, payload):
    canonical = json.dumps(
        {
            "workspace_id": str(workspace_id),
            "connection_id": str(connection_id),
            "exchange": exchange,
            "captured_at": captured_at.isoformat(),
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ExecutionReasonRequest(BaseModel):
    """Human-supplied explanation for changing the workspace kill switch."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("reason must not be blank")
        return normalized


def _require_admin(db: Session, *, user_id: UUID, workspace_id: UUID) -> None:
    try:
        require_workspace_role(
            db,
            user_id=user_id,
            workspace_id=workspace_id,
            allowed_roles=ADMIN_ROLES,
        )
    except WorkspaceNotFound as exc:
        raise HTTPException(status_code=404, detail="Workspace not found") from exc
    except WorkspacePermissionDenied as exc:
        raise HTTPException(
            status_code=403,
            detail="Workspace administrator access required",
        ) from exc


def _execution_service(request: Request) -> ExecutionService:
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "execution_storage_not_configured",
                "message": "Live execution storage is not configured.",
            },
        )
    return ExecutionService(PostgreSQLExecutionRepository(factory))


def _record_payload(record) -> dict[str, object]:
    try:
        request_payload = json.loads(record.request_json)
        pretrade_payload = json.loads(record.pretrade_json)
    except (TypeError, json.JSONDecodeError):
        raise HTTPException(
            status_code=500,
            detail="Stored execution record is invalid",
        ) from None
    return {
        "order_id": record.order_id,
        "workspace_id": record.workspace_id,
        "intent_id": record.intent_id,
        "client_order_id": record.client_order_id,
        "fingerprint": record.fingerprint,
        "state": record.state.value,
        "request": request_payload,
        "pretrade": pretrade_payload,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "approval_actor_id": record.approval_actor_id,
        "approved_at": record.approved_at.isoformat() if record.approved_at else None,
        "approval_expires_at": (
            record.approval_expires_at.isoformat()
            if record.approval_expires_at else None
        ),
        "venue_order_id": record.venue_order_id,
        "account_connection_id": record.account_connection_id,
    }



@router.post("/sessions", status_code=status.HTTP_201_CREATED)
def start_execution_session(
    workspace_id: UUID,
    body: ExecutionSessionStartRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Capture an immutable Binance Spot Testnet opening baseline."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    if body.exclusive_atlas_control is not True:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "dedicated_account_acknowledgement_required",
                "message": "Confirm this sandbox account is dedicated to Atlas and will not be traded manually or by other bots during the session.",
            },
        )

    record = db.scalar(
        select(StoredExchangeConnection)
        .where(
            StoredExchangeConnection.id == body.connection_id,
            StoredExchangeConnection.workspace_id == workspace_id,
        )
        .with_for_update()
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Exchange connection not found")
    if record.exchange != "binance_spot":
        raise HTTPException(
            status_code=409,
            detail="Bitget UTA Demo sessions remain blocked until all UTA product exposure is independently valued",
        )

    settings: Settings = request.app.state.settings
    key = _encryption_key(settings)
    credentials = _decrypt_connection(record, key=key)
    if credentials.get("api_environment", "production") != "testnet":
        raise HTTPException(
            status_code=409,
            detail="Execution sessions are currently restricted to Binance Spot Testnet",
        )

    try:
        clients = _clients_for(record.exchange, credentials)
        if not isinstance(clients.account, BinanceSpotClient):
            raise HTTPException(status_code=409, detail="Unsupported Binance execution client")
        client = clients.account
        _verify_exchange_permissions(record.exchange, clients)
        snapshot = _read_account_snapshot(
            record.exchange,
            clients,
            include_raw_binance_account=True,
        )
        raw_account = snapshot.pop("_raw_account", None)
        account_observed_at = snapshot.pop("_account_observed_at", None)
        if not isinstance(raw_account, dict) or not isinstance(account_observed_at, datetime):
            raise HTTPException(
                status_code=503,
                detail={"code": "signed_account_snapshot_unavailable"},
            )
        if snapshot.get("open_orders"):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "open_orders_must_be_cleared",
                    "message": "Cancel or reconcile existing exchange orders before opening an Atlas session.",
                },
            )
        symbol_universe = _spot_symbol_universe_from_snapshot(snapshot)
        valuation = _build_testnet_risk_valuation_evidence(
            raw_account,
            client,
            connection_id=record.id,
            credential_fingerprint_value=record.credential_fingerprint,
            account_observed_at=account_observed_at,
            captured_at=account_observed_at,
        )
    except HTTPException:
        raise
    except BinanceReadOnlyError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "testnet_account_evidence_unavailable", "message": str(exc)},
        ) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_account_evidence_rejected", "message": str(exc)},
        ) from exc

    if valuation.get("status") != "available":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "testnet_account_valuation_unavailable",
                "message": "Fresh account balances and market marks are required to start a session.",
            },
        )
    quote_currency = valuation.get("quote_currency")
    try:
        baseline_equity = Decimal(str(valuation.get("total_equity")))
        gross_exposure = Decimal(str(valuation.get("gross_exposure")))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_account_valuation_invalid"},
        ) from None
    if (
        not isinstance(quote_currency, str)
        or not quote_currency
        or not baseline_equity.is_finite()
        or baseline_equity <= 0
        or not gross_exposure.is_finite()
        or gross_exposure < 0
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_account_valuation_invalid"},
        )

    captured_at = account_observed_at.astimezone(UTC)
    started_at = captured_at
    payload: dict[str, object] = {
        "environment": "testnet",
        "account_scope": "Binance Spot Testnet",
        "assets": snapshot["assets"],
        "open_orders": [],
        "activity_read_available": True,
        "risk_valuation": valuation,
        "capture_kind": "execution_session_baseline",
        "spot_symbol_universe": [
            {"symbol": symbol, "base_asset": pair[0], "quote_asset": pair[1]}
            for symbol, pair in sorted(symbol_universe.items())
        ],
        "exclusive_atlas_control_acknowledged_by": str(principal.user_id),
        "exclusive_atlas_control_acknowledged_at": started_at.isoformat(),
    }
    snapshot_row = StoredExchangeAccountSnapshot(
        workspace_id=workspace_id,
        connection_id=record.id,
        exchange=record.exchange,
        captured_at=captured_at,
        payload=payload,
        content_hash=_session_snapshot_hash(
            workspace_id,
            record.id,
            record.exchange,
            captured_at,
            payload,
        ),
    )
    db.add(snapshot_row)
    db.flush()
    session_row = StoredExecutionSession(
        id=uuid4(),
        workspace_id=workspace_id,
        connection_id=record.id,
        baseline_snapshot_id=snapshot_row.id,
        exchange="binance_spot",
        environment="testnet",
        credential_fingerprint=record.credential_fingerprint,
        baseline_snapshot_hash=snapshot_row.content_hash,
        quote_currency=quote_currency,
        baseline_equity=format(baseline_equity, "f"),
        peak_equity=format(baseline_equity, "f"),
        started_at=started_at,
        status="active",
        created_by_user_id=principal.user_id,
    )
    db.add(session_row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_already_active"},
        ) from None
    return {
        "session": _session_payload(session_row),
        "baseline_snapshot_id": str(snapshot_row.id),
        "baseline_snapshot_hash": snapshot_row.content_hash,
        "execution_ready": False,
        "readiness_blockers": _session_payload(session_row)["readiness_blockers"],
    }



@router.get("/sessions/active")
def read_active_execution_session(
    workspace_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Return the workspace active sandbox session without credential material."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    records = db.scalars(
        select(StoredExecutionSession)
        .where(
            StoredExecutionSession.workspace_id == workspace_id,
            StoredExecutionSession.status == "active",
        )
        .order_by(StoredExecutionSession.started_at.desc())
    ).all()
    return {"sessions": [_session_payload(record) for record in records]}


@router.post("/sessions/{session_id}/close")
def close_execution_session(
    workspace_id: UUID,
    session_id: UUID,
    body: ExecutionSessionCloseRequest,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Close an active execution session without interacting with the exchange."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    record = db.scalar(
        select(StoredExecutionSession)
        .where(
            StoredExecutionSession.id == session_id,
            StoredExecutionSession.workspace_id == workspace_id,
        )
        .with_for_update()
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Execution session not found")
    if record.status != "active":
        raise HTTPException(status_code=409, detail="Execution session is not active")
    unresolved_order = db.scalar(
        select(StoredExecutionOrder.order_id)
        .where(
            StoredExecutionOrder.workspace_id == workspace_id,
            StoredExecutionOrder.account_connection_id == str(record.connection_id),
            StoredExecutionOrder.state.in_([
                "awaiting_approval",
                "approved",
                "submitting",
                "unknown",
                "submitted",
                "partially_filled",
            ]),
        )
        .limit(1)
    )
    if unresolved_order is not None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "unresolved_execution_order",
                "order_id": unresolved_order,
                "message": "Reconcile, fill or cancel every outstanding Atlas order before closing this session.",
            },
        )
    record.status = "closed"
    record.ended_at = datetime.now(UTC)
    db.commit()
    return {"session": _session_payload(record), "close_reason": body.reason}


def _readiness_utc(value: datetime) -> datetime:
    """Normalize database timestamps returned by timezone-aware and SQLite stores."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@router.get("/readiness")
def read_execution_readiness(
    workspace_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Return Testnet order-path availability and remaining evidence qualification blockers."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    checked_at = datetime.now(UTC)
    utc_date = checked_at.date()
    halt = db.get(StoredExecutionHalt, workspace_id)
    halted = bool(halt.halted) if halt is not None else False
    sessions = db.scalars(
        select(StoredExecutionSession)
        .where(
            StoredExecutionSession.workspace_id == workspace_id,
            StoredExecutionSession.status == "active",
        )
        .order_by(StoredExecutionSession.started_at.desc())
    ).all()

    session_results: list[dict[str, object]] = []
    for session_record in sessions:
        blockers: list[dict[str, str]] = []
        connection = db.scalar(
            select(StoredExchangeConnection).where(
                StoredExchangeConnection.id == session_record.connection_id,
                StoredExchangeConnection.workspace_id == workspace_id,
            )
        )
        if (
            connection is None
            or connection.status != "connected"
            or connection.revoked_at is not None
            or not connection.credential_ciphertext
        ):
            blockers.append({
                "code": "exchange_connection_inactive",
                "message": "The session's exchange connection is missing, revoked or inactive.",
            })
        elif connection.credential_fingerprint != session_record.credential_fingerprint:
            blockers.append({
                "code": "exchange_credentials_changed",
                "message": "The connected exchange credentials no longer match the session approval.",
            })
        if session_record.exchange != "binance_spot" or session_record.environment != "testnet":
            blockers.append({
                "code": "unsupported_execution_environment",
                "message": "The current execution session is not a qualified Binance Spot Testnet session.",
            })

        baseline = db.scalar(
            select(StoredDailyAccountBaseline).where(
                StoredDailyAccountBaseline.workspace_id == workspace_id,
                StoredDailyAccountBaseline.connection_id == session_record.connection_id,
                StoredDailyAccountBaseline.utc_date == utc_date,
            )
        )
        baseline_payload: dict[str, object]
        if baseline is None:
            baseline_payload = {
                "status": "unavailable",
                "utc_date": utc_date.isoformat(),
                "reason_code": "utc_daily_baseline_missing",
            }
            blockers.append({
                "code": "utc_daily_baseline_missing",
                "message": "No verified UTC-day opening equity baseline exists for this account today.",
            })
        else:
            source_snapshot = db.get(
                StoredExchangeAccountSnapshot,
                baseline.source_snapshot_id,
            )
            source_snapshot_hash_valid = (
                source_snapshot is not None
                and source_snapshot.content_hash == _session_snapshot_hash(
                    workspace_id,
                    session_record.connection_id,
                    session_record.exchange,
                    _readiness_utc(source_snapshot.captured_at),
                    source_snapshot.payload,
                )
            )
            baseline_hash_valid = baseline.content_hash == _baseline_hash(
                workspace_id=baseline.workspace_id,
                connection_id=baseline.connection_id,
                source_snapshot_id=baseline.source_snapshot_id,
                exchange=baseline.exchange,
                utc_date=baseline.utc_date,
                baseline_at=_readiness_utc(baseline.baseline_at),
                credential_fingerprint=baseline.credential_fingerprint,
                source_snapshot_hash=baseline.source_snapshot_hash,
                quote_currency=baseline.quote_currency,
                total_equity=baseline.total_equity,
                gross_exposure=baseline.gross_exposure,
            )
            baseline_valid = (
                baseline.exchange == session_record.exchange
                and baseline.environment == session_record.environment
                and baseline.credential_fingerprint == session_record.credential_fingerprint
                and baseline.source_snapshot_hash == (
                    source_snapshot.content_hash if source_snapshot is not None else None
                )
                and source_snapshot_hash_valid
                and baseline_hash_valid
                and source_snapshot is not None
                and source_snapshot.workspace_id == workspace_id
                and source_snapshot.connection_id == session_record.connection_id
                and source_snapshot.exchange == session_record.exchange
                and source_snapshot.payload.get("capture_kind") == "scheduled_utc_daily_baseline"
                and isinstance(source_snapshot.payload.get("spot_symbol_universe"), list)
                and bool(source_snapshot.payload.get("spot_symbol_universe"))
                and isinstance(source_snapshot.payload.get("risk_valuation"), dict)
                and source_snapshot.payload["risk_valuation"].get("status") == "available"
            )
            if baseline_valid:
                baseline_payload = {
                    "status": "available",
                    "utc_date": baseline.utc_date.isoformat(),
                    "baseline_at": _readiness_utc(baseline.baseline_at).isoformat(),
                    "quote_currency": baseline.quote_currency,
                    "total_equity": baseline.total_equity,
                    "gross_exposure": baseline.gross_exposure,
                    "source_snapshot_id": str(baseline.source_snapshot_id),
                    "source_snapshot_hash": baseline.source_snapshot_hash,
                }
            else:
                baseline_payload = {
                    "status": "invalid",
                    "utc_date": baseline.utc_date.isoformat(),
                    "reason_code": "utc_daily_baseline_integrity_or_identity_mismatch",
                }
                blockers.append({
                    "code": "utc_daily_baseline_invalid",
                    "message": "The stored daily baseline does not match the active session's account identity or source snapshot.",
                })

        opening_snapshot = db.get(
            StoredExchangeAccountSnapshot,
            session_record.baseline_snapshot_id,
        )
        opening_snapshot_valid = (
            opening_snapshot is not None
            and opening_snapshot.workspace_id == workspace_id
            and opening_snapshot.connection_id == session_record.connection_id
            and opening_snapshot.exchange == session_record.exchange
            and opening_snapshot.content_hash == session_record.baseline_snapshot_hash
            and opening_snapshot.content_hash == _session_snapshot_hash(
                workspace_id,
                session_record.connection_id,
                session_record.exchange,
                _readiness_utc(opening_snapshot.captured_at),
                opening_snapshot.payload,
            )
            and opening_snapshot.payload.get("capture_kind") == "execution_session_baseline"
        )
        if not opening_snapshot_valid:
            blockers.append({
                "code": "execution_session_baseline_invalid",
                "message": "The session opening snapshot or its integrity hash could not be verified.",
            })

        latest_snapshot = db.scalar(
            select(StoredExchangeAccountSnapshot)
            .where(
                StoredExchangeAccountSnapshot.workspace_id == workspace_id,
                StoredExchangeAccountSnapshot.connection_id == session_record.connection_id,
            )
            .order_by(
                StoredExchangeAccountSnapshot.captured_at.desc(),
                StoredExchangeAccountSnapshot.id.desc(),
            )
            .limit(1)
        )
        snapshot_payload: dict[str, object]
        if latest_snapshot is None:
            snapshot_payload = {"status": "missing", "age_seconds": None}
            blockers.append({
                "code": "account_snapshot_missing",
                "message": "No account snapshot has been captured for the active session.",
            })
        else:
            age_seconds = (checked_at - _readiness_utc(latest_snapshot.captured_at)).total_seconds()
            payload = latest_snapshot.payload if isinstance(latest_snapshot.payload, dict) else {}
            risk_valuation = payload.get("risk_valuation")
            registry = payload.get("spot_symbol_universe")
            registry_available = (
                payload.get("spot_symbol_universe_status") == "available"
                or (
                    payload.get("capture_kind") == "execution_session_baseline"
                    and isinstance(registry, list)
                    and bool(registry)
                )
                or (
                    payload.get("capture_kind") == "scheduled_utc_daily_baseline"
                    and isinstance(registry, list)
                    and bool(registry)
                )
            )
            latest_snapshot_hash_valid = latest_snapshot.content_hash == _session_snapshot_hash(
                workspace_id,
                session_record.connection_id,
                latest_snapshot.exchange,
                _readiness_utc(latest_snapshot.captured_at),
                latest_snapshot.payload,
            )
            snapshot_identity_valid = (
                latest_snapshot_hash_valid
                and latest_snapshot.workspace_id == workspace_id
                and latest_snapshot.connection_id == session_record.connection_id
                and latest_snapshot.exchange == session_record.exchange
                and isinstance(risk_valuation, dict)
                and risk_valuation.get("status") == "available"
                and risk_valuation.get("account_connection_id") == str(session_record.connection_id)
                and risk_valuation.get("account_credential_fingerprint")
                    == session_record.credential_fingerprint
            )
            open_orders = payload.get("open_orders")
            open_order_count = len(open_orders) if isinstance(open_orders, list) else None
            if age_seconds < 0 or age_seconds > 60:
                blockers.append({
                    "code": "account_snapshot_stale",
                    "message": "The latest signed account valuation is missing or older than 60 seconds.",
                })
            if not snapshot_identity_valid:
                blockers.append({
                    "code": "account_valuation_unavailable",
                    "message": "The latest snapshot has no valid account-bound Testnet valuation.",
                })
            if not registry_available:
                blockers.append({
                    "code": "spot_symbol_universe_unavailable",
                    "message": "The latest account snapshot does not contain a verified Spot symbol universe.",
                })
            if open_order_count is None or open_order_count > 0:
                blockers.append({
                    "code": "open_orders_unreconciled",
                    "message": "The current snapshot does not prove that all existing open orders are cleared or reconciled.",
                })
            snapshot_payload = {
                "status": (
                    "fresh" if 0 <= age_seconds <= 60 and snapshot_identity_valid
                    and registry_available else "stale_or_incomplete"
                ),
                "captured_at": _readiness_utc(latest_snapshot.captured_at).isoformat(),
                "age_seconds": round(age_seconds, 3),
                "open_order_count": open_order_count,
                "spot_symbol_universe_status": "available" if registry_available else "unavailable",
                "risk_valuation_status": (
                    risk_valuation.get("status") if isinstance(risk_valuation, dict) else "unavailable"
                ),
            }

        blockers.append({
            "code": "account_wide_activity_coverage_not_established",
            "message": "Complete account-wide order and fill history is not yet persisted and reconciled for this session.",
        })
        blockers.append({
            "code": "session_ledger_reconciliation_required_at_submission",
            "message": "The authenticated Testnet order route is enabled. Each order is still blocked until fresh signed balances reconcile exactly to the session opening ledger plus Atlas fills and the server-side pre-trade gates pass.",
        })
        if halted:
            blockers.append({
                "code": "workspace_execution_halted",
                "message": "The workspace emergency stop is active.",
            })

        session_results.append({
            "session": _session_payload(session_record),
            "connection_status": connection.status if connection is not None else "missing",
            "daily_baseline": baseline_payload,
            "latest_account_snapshot": snapshot_payload,
            "activity_coverage": {
                "status": "not_established",
                "account_wide": False,
                "orders_today": None,
                "daily_loss": None,
            },
            "execution_ready": False,
            "order_submission_enabled": False,
            "order_submission_route_enabled": True,
            "readiness_blockers": blockers,
        })

    if not sessions:
        workspace_blockers = [{
            "code": "active_execution_session_required",
            "message": "Open a dedicated Binance Spot Testnet execution session before qualification.",
        }]
        if halted:
            workspace_blockers.append({
                "code": "workspace_execution_halted",
                "message": "The workspace emergency stop is active.",
            })
    else:
        workspace_blockers = []
    return {
        "workspace_id": str(workspace_id),
        "checked_at": checked_at.isoformat(),
        "halted": halted,
        "execution_ready": False,
        "order_submission_enabled": False,
        "order_submission_route_enabled": True,
        "sessions": session_results,
        "readiness_blockers": workspace_blockers,
    }


@router.get("/status")
def read_execution_status(
    workspace_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Return the workspace live-execution halt state to an administrator."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    halt = db.get(StoredExecutionHalt, workspace_id)
    if halt is None:
        return {"halted": False, "reason": None, "actor_id": None, "updated_at": None}
    updated_at = halt.updated_at
    if updated_at.tzinfo is None or updated_at.utcoffset() is None:
        updated_at = updated_at.replace(tzinfo=UTC)
    return {
        "halted": bool(halt.halted),
        "reason": halt.reason,
        "actor_id": halt.actor_id,
        "updated_at": updated_at.isoformat(),
    }


@router.post("/halt")
def halt_execution(
    workspace_id: UUID,
    body: ExecutionReasonRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Stop new live order submissions for this workspace."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _execution_service(request)
    service.halt(
        str(workspace_id),
        actor_id=str(principal.user_id),
        reason=body.reason,
        actor_type="human",
        now=datetime.now(UTC),
    )
    return {"halted": True, "reason": body.reason}


@router.post("/resume")
def resume_execution(
    workspace_id: UUID,
    body: ExecutionReasonRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Resume execution after a human operator has reviewed the halt reason."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _execution_service(request)
    service.resume(
        str(workspace_id),
        actor_id=str(principal.user_id),
        reason=body.reason,
        actor_type="human",
        now=datetime.now(UTC),
    )
    return {"halted": False, "reason": body.reason}


@router.get("/orders")
def list_execution_orders(
    workspace_id: UUID,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, object]:
    """List persisted live execution lifecycle records for this workspace."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _execution_service(request)
    records = service.repository.list_orders(workspace_id=str(workspace_id), limit=limit)
    return {"orders": [_record_payload(record) for record in records]}


@router.get("/orders/{order_id}/fills")
def list_execution_order_fills(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """List normalized provider fills and original-asset fees for one workspace order."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _execution_service(request)
    try:
        service.repository.get(order_id, workspace_id=str(workspace_id))
        fills = service.repository.list_fills(order_id, workspace_id=str(workspace_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="Execution order not found") from None
    return {"fills": [fill.to_payload() for fill in fills]}


@router.get("/orders/{order_id}")
def read_execution_order(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Read one persisted order without exposing credentials or crossing workspaces."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _execution_service(request)
    try:
        record = service.repository.get(order_id, workspace_id=str(workspace_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="Execution order not found") from None
    return {"order": _record_payload(record)}
