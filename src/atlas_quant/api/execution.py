"""Authenticated monitoring and operator controls for live execution."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from atlas_quant.api.auth import AuthenticatedPrincipal, require_authenticated_principal
from atlas_quant.api.account_activity_reconciliation import (
    ActivityReconciliationError,
    SymbolActivityEvidence,
    reconcile_daily_account_activity,
)
from atlas_quant.api.database import get_session
from atlas_quant.api.execution_adapters import build_binance_testnet_adapter
from atlas_quant.api.execution_risk import (
    SpotValuationError,
    build_binance_spot_account_valuation,
    build_binance_testnet_risk_context,
    required_binance_spot_symbols,
)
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
from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.execution.binance_readonly import BinanceReadOnlyError, BinanceSpotClient
from atlas_quant.execution.contracts import (
    ExecutionRequest,
    ExecutionState,
    OrderType,
    execution_fingerprint,
)
from atlas_quant.execution.binance_history import fetch_binance_spot_activity_window
from atlas_quant.execution.postgres_repository import PostgreSQLExecutionRepository
from atlas_quant.execution.service import (
    ExecutionApprovalError,
    ExecutionFillReconciliationIncomplete,
    ExecutionHalted,
    ExecutionService,
    ExecutionSubmissionUnknown,
)
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import OrderIntent
from atlas_quant.paper.pretrade import PreTradeDecision, evaluate_pretrade
from atlas_quant.paper.risk import RiskConfig, RiskEngine

router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}/execution",
    tags=["execution"],
)

# V0.1 first qualifies one dedicated sandbox market. This keeps the initial
# reconciled execution scope narrow; adding markets requires expanding this policy.
_INITIAL_ALLOWED_INSTRUMENTS = ("BTC/USDT",)
_INITIAL_ALLOWED_ASSETS = frozenset({"BTC", "USDT"})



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


class ExecutionOrderRequest(BaseModel):
    """One BTC/USDT cash-funded Spot order. Risk evidence is host-derived."""

    model_config = ConfigDict(extra="forbid")

    intent_id: UUID
    connection_id: UUID
    instrument_id: Literal["BTC/USDT"] = "BTC/USDT"
    side: Literal["buy", "sell"]
    quantity: Decimal
    order_type: Literal["market", "limit"] = "market"
    limit_price: Decimal | None = None
    time_in_force: Literal["GTC", "IOC", "FOK"] = "GTC"
    preview_fingerprint: str | None = None
    confirm: bool = False

    @field_validator("preview_fingerprint")
    @classmethod
    def valid_preview_fingerprint(cls, value: str | None) -> str | None:
        if value is not None and (
            len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)
        ):
            raise ValueError("preview_fingerprint must be a lowercase SHA-256 digest")
        return value

    @field_validator("quantity")
    @classmethod
    def positive_quantity(cls, value: Decimal) -> Decimal:
        if not value.is_finite() or value <= 0:
            raise ValueError("quantity must be a finite positive decimal")
        return value

    @field_validator("limit_price")
    @classmethod
    def positive_limit_price(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (not value.is_finite() or value <= 0):
            raise ValueError("limit_price must be a finite positive decimal")
        return value

    @model_validator(mode="after")
    def validate_order_shape(self):
        if self.order_type == "market" and self.limit_price is not None:
            raise ValueError("market orders must not include limit_price")
        if self.order_type == "limit" and self.limit_price is None:
            raise ValueError("limit orders require limit_price")
        return self


def _session_payload(record: StoredExecutionSession) -> dict[str, object]:
    blockers = [
        "allowed_instrument_activity_coverage_not_yet_established",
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


def _require_initial_session_asset_scope(
    rows: object,
    *,
    field_name: str,
) -> None:
    """Require the V0.1 dedicated account to hold only BTC and USDT."""
    if not isinstance(rows, list):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "account_asset_scope_unavailable",
                "message": f"{field_name} are unavailable.",
            },
        )
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise HTTPException(
                status_code=409,
                detail={"code": "account_asset_scope_invalid", "message": f"{field_name} contain a malformed row."},
            )
        asset = row.get("asset")
        if (
            not isinstance(asset, str)
            or not asset.isalnum()
            or asset != asset.upper()
            or asset in seen
        ):
            raise HTTPException(
                status_code=409,
                detail={"code": "account_asset_scope_invalid", "message": f"{field_name} contain an invalid or duplicate asset code."},
            )
        seen.add(asset)
        available_value = row.get("available_quantity", row.get("available", row.get("free", "0")))
        locked_value = row.get("locked_quantity", row.get("locked", "0"))
        if (
            isinstance(available_value, (bool, float))
            or isinstance(locked_value, (bool, float))
            or available_value is None
            or locked_value is None
        ):
            raise HTTPException(
                status_code=409,
                detail={"code": "account_asset_scope_invalid", "message": f"{field_name} contain an invalid quantity."},
            )
        try:
            available = Decimal(str(available_value))
            locked = Decimal(str(locked_value))
        except (InvalidOperation, TypeError, ValueError):
            raise HTTPException(
                status_code=409,
                detail={"code": "account_asset_scope_invalid", "message": f"{field_name} contain an invalid quantity."},
            ) from None
        if (
            not available.is_finite()
            or not locked.is_finite()
            or available < 0
            or locked < 0
        ):
            raise HTTPException(
                status_code=409,
                detail={"code": "account_asset_scope_invalid", "message": f"{field_name} contain a non-finite or negative quantity."},
            )
        if asset not in _INITIAL_ALLOWED_ASSETS and available + locked > 0:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "unsupported_session_asset",
                    "message": "The initial Atlas execution session is restricted to BTC and USDT balances. Move other assets out before opening this dedicated Testnet session.",
                    "asset": asset,
                },
            )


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
        _require_initial_session_asset_scope(
            snapshot.get("assets"),
            field_name="current Binance Spot Testnet assets",
        )
        symbol_universe = _spot_symbol_universe_from_snapshot(snapshot)
        if symbol_universe.get("BTCUSDT") != ("BTC", "USDT"):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "initial_execution_market_unavailable",
                    "message": "The initial execution session requires the BTC/USDT Spot market.",
                },
            )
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
        "allowed_instrument_ids": list(_INITIAL_ALLOWED_INSTRUMENTS),
        "activity_scope": "atlas_allowed_spot_instruments",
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



@router.post("/sessions/{session_id}/refresh-evidence")
def refresh_execution_session_evidence(
    workspace_id: UUID,
    session_id: UUID,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Reconcile the complete order/fill history for the session's allowed BTC/USDT scope."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    session_record = db.scalar(
        select(StoredExecutionSession)
        .where(
            StoredExecutionSession.id == session_id,
            StoredExecutionSession.workspace_id == workspace_id,
        )
        .with_for_update()
    )
    if session_record is None:
        raise HTTPException(status_code=404, detail="Execution session not found")
    if session_record.status != "active":
        raise HTTPException(status_code=409, detail="Execution session is not active")
    if session_record.exchange != "binance_spot" or session_record.environment != "testnet":
        raise HTTPException(
            status_code=409,
            detail={"code": "unsupported_execution_environment"},
        )

    opening_snapshot = db.get(StoredExchangeAccountSnapshot, session_record.baseline_snapshot_id)
    if (
        opening_snapshot is None
        or opening_snapshot.workspace_id != workspace_id
        or opening_snapshot.connection_id != session_record.connection_id
        or opening_snapshot.exchange != "binance_spot"
        or opening_snapshot.content_hash != session_record.baseline_snapshot_hash
        or opening_snapshot.content_hash != _session_snapshot_hash(
            workspace_id,
            session_record.connection_id,
            "binance_spot",
            _readiness_utc(opening_snapshot.captured_at),
            opening_snapshot.payload,
        )
        or opening_snapshot.payload.get("capture_kind") != "execution_session_baseline"
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_baseline_invalid"},
        )
    allowed_instruments = opening_snapshot.payload.get("allowed_instrument_ids")
    if tuple(allowed_instruments or ()) != _INITIAL_ALLOWED_INSTRUMENTS:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "session_instrument_scope_missing",
                "message": "This session does not carry the current BTC/USDT-only scope. Open a new dedicated Testnet session.",
            },
        )

    connection = db.scalar(
        select(StoredExchangeConnection)
        .where(
            StoredExchangeConnection.id == session_record.connection_id,
            StoredExchangeConnection.workspace_id == workspace_id,
        )
        .with_for_update()
    )
    if (
        connection is None
        or connection.status != "connected"
        or connection.revoked_at is not None
        or not connection.credential_ciphertext
    ):
        raise HTTPException(status_code=409, detail="Exchange connection is not active")
    if connection.credential_fingerprint != session_record.credential_fingerprint:
        raise HTTPException(
            status_code=409,
            detail={"code": "exchange_credentials_changed"},
        )

    checked_at = datetime.now(UTC)
    baseline = db.scalar(
        select(StoredDailyAccountBaseline).where(
            StoredDailyAccountBaseline.workspace_id == workspace_id,
            StoredDailyAccountBaseline.connection_id == session_record.connection_id,
            StoredDailyAccountBaseline.utc_date == checked_at.date(),
        )
    )
    if baseline is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "utc_daily_baseline_missing",
                "message": "A verified UTC-day opening baseline must exist before account activity can be reconciled.",
            },
        )
    baseline_snapshot = db.get(StoredExchangeAccountSnapshot, baseline.source_snapshot_id)
    baseline_snapshot_hash_valid = (
        baseline_snapshot is not None
        and baseline_snapshot.workspace_id == workspace_id
        and baseline_snapshot.connection_id == session_record.connection_id
        and baseline_snapshot.exchange == "binance_spot"
        and baseline_snapshot.payload.get("capture_kind") == "scheduled_utc_daily_baseline"
        and baseline_snapshot.content_hash == _session_snapshot_hash(
            workspace_id,
            session_record.connection_id,
            "binance_spot",
            _readiness_utc(baseline_snapshot.captured_at),
            baseline_snapshot.payload,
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
    if (
        not baseline_snapshot_hash_valid
        or not baseline_hash_valid
        or baseline.exchange != session_record.exchange
        or baseline.environment != session_record.environment
        or baseline.credential_fingerprint != session_record.credential_fingerprint
        or baseline.source_snapshot_hash != baseline_snapshot.content_hash
        or baseline.quote_currency != session_record.quote_currency
        or not isinstance(baseline_snapshot.payload.get("assets"), list)
        or not isinstance(baseline_snapshot.payload.get("risk_valuation"), dict)
        or baseline_snapshot.payload["risk_valuation"].get("status") != "available"
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "utc_daily_baseline_invalid",
                "message": "The daily baseline failed its account, credential or integrity checks.",
            },
        )
    _require_initial_session_asset_scope(
        baseline_snapshot.payload["assets"],
        field_name="daily baseline assets",
    )

    settings: Settings = request.app.state.settings
    key = _encryption_key(settings)
    credentials = _decrypt_connection(connection, key=key)
    if credentials.get("api_environment", "production") != "testnet":
        raise HTTPException(
            status_code=409,
            detail={"code": "production_credentials_refused"},
        )

    try:
        clients = _clients_for(connection.exchange, credentials)
        if not isinstance(clients.account, BinanceSpotClient) or not isinstance(clients.trading, BinanceSpotClient):
            raise HTTPException(status_code=409, detail="Unsupported Binance Testnet client")
        _verify_exchange_permissions(connection.exchange, clients)
        account_snapshot = _read_account_snapshot(
            connection.exchange,
            clients,
            include_raw_binance_account=True,
        )
        raw_account = account_snapshot.pop("_raw_account", None)
        account_observed_at = account_snapshot.pop("_account_observed_at", None)
        if not isinstance(raw_account, dict) or not isinstance(account_observed_at, datetime):
            raise HTTPException(
                status_code=503,
                detail={"code": "signed_account_snapshot_unavailable"},
            )
        _require_initial_session_asset_scope(
            account_snapshot.get("assets"),
            field_name="current account assets",
        )
        if account_snapshot.get("open_orders"):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "open_orders_must_be_cleared",
                    "message": "All exchange open orders must be cleared before refreshing session evidence.",
                },
            )
        symbol_universe = _spot_symbol_universe_from_snapshot(account_snapshot)
        if symbol_universe.get("BTCUSDT") != ("BTC", "USDT"):
            raise HTTPException(
                status_code=409,
                detail={"code": "initial_execution_market_unavailable"},
            )
        valuation = _build_testnet_risk_valuation_evidence(
            raw_account,
            clients.account,
            connection_id=connection.id,
            credential_fingerprint_value=connection.credential_fingerprint,
            account_observed_at=account_observed_at,
            captured_at=account_observed_at,
        )
        if valuation.get("status") != "available":
            raise HTTPException(
                status_code=409,
                detail={"code": "testnet_account_valuation_unavailable"},
            )

        window_start_ms = int(_readiness_utc(baseline.baseline_at).timestamp() * 1000)
        window_end_ms = int(_readiness_utc(account_observed_at).timestamp() * 1000)
        if window_end_ms < window_start_ms:
            raise HTTPException(
                status_code=409,
                detail={"code": "activity_window_invalid"},
            )
        history = fetch_binance_spot_activity_window(
            clients.trading,
            symbol="BTCUSDT",
            start_time_ms=window_start_ms,
            end_time_ms=window_end_ms,
            limit=1000,
            max_requests_per_feed=32,
        )
    except HTTPException:
        raise
    except BinanceReadOnlyError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "testnet_activity_evidence_unavailable", "message": str(exc)},
        ) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_activity_evidence_rejected", "message": str(exc)},
        ) from exc

    try:
        reconciliation = reconcile_daily_account_activity(
            baseline_snapshot.payload["assets"],
            raw_account,
            (
                SymbolActivityEvidence(
                    symbol="BTCUSDT",
                    orders_complete=history.orders_complete,
                    fills_complete=history.fills_complete,
                    orders=history.orders,
                    fills=history.fills,
                ),
            ),
            quote_currency="USDT",
            allowed_instrument_ids=allowed_instruments,
            start_time_ms=window_start_ms,
            end_time_ms=window_end_ms,
            baseline_equity=Decimal(baseline.total_equity),
            current_equity=Decimal(str(valuation["total_equity"])),
            spot_symbol_universe={"BTCUSDT": ("BTC", "USDT")},
        )
    except (ActivityReconciliationError, InvalidOperation, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "account_activity_reconciliation_rejected", "message": str(exc)},
        ) from exc

    captured_at = _readiness_utc(account_observed_at)
    activity_coverage: dict[str, object] = {
        "status": "complete" if reconciliation.risk_evidence_available else "incomplete",
        "scope": "atlas_allowed_spot_instruments",
        "risk_evidence_available": reconciliation.risk_evidence_available,
        "session_id": str(session_record.id),
        "connection_id": str(connection.id),
        "credential_fingerprint": connection.credential_fingerprint,
        "baseline_id": str(baseline.id),
        "baseline_source_snapshot_hash": baseline.source_snapshot_hash,
        "window_start_ms": window_start_ms,
        "window_end_ms": window_end_ms,
        "required_symbols": list(reconciliation.required_symbols),
        "missing_symbols": list(reconciliation.missing_symbols),
        "incomplete_symbols": list(reconciliation.incomplete_symbols),
        "orders_today": reconciliation.orders_today,
        "daily_loss": (
            format(reconciliation.daily_loss, "f")
            if reconciliation.daily_loss is not None else None
        ),
        "balance_differences": [
            {
                "asset": item.asset,
                "expected": format(item.expected, "f"),
                "observed": format(item.observed, "f"),
            }
            for item in reconciliation.balance_differences
        ],
        "rejection_codes": list(reconciliation.rejection_codes),
        "orders_complete": history.orders_complete,
        "fills_complete": history.fills_complete,
        "order_requests": history.order_requests,
        "fill_requests": history.fill_requests,
        "unresolved_order_windows": [list(item) for item in history.unresolved_order_windows],
        "unresolved_fill_windows": [list(item) for item in history.unresolved_fill_windows],
        "captured_at": captured_at.isoformat(),
    }
    payload: dict[str, object] = {
        "environment": "testnet",
        "account_scope": "Binance Spot Testnet",
        "assets": account_snapshot["assets"],
        "open_orders": [],
        "activity_read_available": True,
        "risk_valuation": valuation,
        "spot_symbol_universe": [
            {"symbol": symbol, "base_asset": pair[0], "quote_asset": pair[1]}
            for symbol, pair in sorted(symbol_universe.items())
        ],
        "spot_symbol_universe_status": "available",
        "capture_kind": "execution_session_activity_evidence",
        "allowed_instrument_ids": list(allowed_instruments),
        "activity_scope": "atlas_allowed_spot_instruments",
        "activity_coverage": activity_coverage,
        "activity_evidence": [
            {
                "symbol": history.symbol,
                "orders": list(history.orders),
                "fills": list(history.fills),
            }
        ],
    }
    snapshot_row = StoredExchangeAccountSnapshot(
        workspace_id=workspace_id,
        connection_id=connection.id,
        exchange=connection.exchange,
        captured_at=captured_at,
        payload=payload,
        content_hash=_session_snapshot_hash(
            workspace_id,
            connection.id,
            connection.exchange,
            captured_at,
            payload,
        ),
    )
    db.add(snapshot_row)
    connection.last_synced_at = captured_at
    connection.last_error_code = None
    db.commit()
    return {
        "snapshot_id": str(snapshot_row.id),
        "snapshot_hash": snapshot_row.content_hash,
        "captured_at": captured_at.isoformat(),
        "activity_coverage": activity_coverage,
        "execution_ready": False,
        "order_submission_enabled": False,
        "readiness_blockers": (
            [] if reconciliation.risk_evidence_available else list(reconciliation.rejection_codes)
        ),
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
    """Return evidence-backed sandbox readiness without enabling order submission."""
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
        activity_payload: dict[str, object] = {
            "status": "not_established",
            "scope": "atlas_allowed_spot_instruments",
            "orders_today": None,
            "daily_loss": None,
        }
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

            coverage = payload.get("activity_coverage")
            coverage_daily_loss: Decimal | None = None
            coverage_orders_today: int | None = None
            coverage_valid = False
            parsed_coverage_time: datetime | None = None
            if isinstance(coverage, dict):
                raw_daily_loss = coverage.get("daily_loss")
                raw_orders_today = coverage.get("orders_today")
                try:
                    if isinstance(raw_daily_loss, str) and raw_daily_loss.strip():
                        parsed_daily_loss = Decimal(raw_daily_loss)
                        if parsed_daily_loss.is_finite() and parsed_daily_loss >= 0:
                            coverage_daily_loss = parsed_daily_loss
                    if (
                        isinstance(raw_orders_today, int)
                        and not isinstance(raw_orders_today, bool)
                        and raw_orders_today >= 0
                    ):
                        coverage_orders_today = raw_orders_today
                except (InvalidOperation, TypeError, ValueError):
                    coverage_daily_loss = None
                    coverage_orders_today = None

                raw_coverage_time = coverage.get("captured_at")
                try:
                    parsed_coverage_time = (
                        datetime.fromisoformat(raw_coverage_time)
                        if isinstance(raw_coverage_time, str)
                        else None
                    )
                except ValueError:
                    parsed_coverage_time = None
                expected_baseline_hash = baseline_payload.get("source_snapshot_hash")
                coverage_valid = (
                    latest_snapshot_hash_valid
                    and latest_snapshot.exchange == "binance_spot"
                    and payload.get("capture_kind") == "execution_session_activity_evidence"
                    and payload.get("activity_scope") == "atlas_allowed_spot_instruments"
                    and payload.get("allowed_instrument_ids") == list(_INITIAL_ALLOWED_INSTRUMENTS)
                    and coverage.get("required_symbols") == ["BTCUSDT"]
                    and coverage.get("status") == "complete"
                    and coverage.get("risk_evidence_available") is True
                    and coverage.get("scope") == "atlas_allowed_spot_instruments"
                    and coverage.get("session_id") == str(session_record.id)
                    and coverage.get("connection_id") == str(session_record.connection_id)
                    and coverage.get("credential_fingerprint") == session_record.credential_fingerprint
                    and isinstance(expected_baseline_hash, str)
                    and coverage.get("baseline_source_snapshot_hash") == expected_baseline_hash
                    and coverage.get("missing_symbols") == []
                    and coverage.get("incomplete_symbols") == []
                    and coverage.get("balance_differences") == []
                    and coverage.get("rejection_codes") == []
                    and coverage_daily_loss is not None
                    and coverage_orders_today is not None
                    and parsed_coverage_time is not None
                    and parsed_coverage_time.tzinfo is not None
                    and 0 <= age_seconds <= 60
                    and parsed_coverage_time.astimezone(UTC) == _readiness_utc(latest_snapshot.captured_at)
                    and coverage.get("window_end_ms") == int(
                        _readiness_utc(latest_snapshot.captured_at).timestamp() * 1000
                    )
                    and baseline_payload.get("status") == "available"
                )

            if coverage_valid:
                activity_payload = {
                    "status": "complete",
                    "scope": "atlas_allowed_spot_instruments",
                    "allowed_instrument_ids": list(_INITIAL_ALLOWED_INSTRUMENTS),
                    "required_symbols": ["BTCUSDT"],
                    "orders_today": coverage_orders_today,
                    "daily_loss": format(coverage_daily_loss, "f"),
                    "captured_at": parsed_coverage_time.astimezone(UTC).isoformat(),
                    "window_start_ms": coverage.get("window_start_ms"),
                    "window_end_ms": coverage.get("window_end_ms"),
                }
            else:
                blockers.append({
                    "code": "allowed_instrument_activity_coverage_not_established",
                    "message": "Complete order/fill pagination and exact balance reconciliation for Atlas's allowed BTC/USDT session scope have not been established.",
                })

        if latest_snapshot is None:
            blockers.append({
                "code": "allowed_instrument_activity_coverage_not_established",
                "message": "No signed account activity evidence has been captured for the active session.",
            })
        if halted:
            blockers.append({
                "code": "workspace_execution_halted",
                "message": "The workspace emergency stop is active.",
            })

        supervised_enabled = (
            coverage_valid
            and not halted
            and connection is not None
            and connection.status == "connected"
            and connection.revoked_at is None
            and not blockers
        )
        session_results.append({
            "session": _session_payload(session_record),
            "connection_status": connection.status if connection is not None else "missing",
            "daily_baseline": baseline_payload,
            "latest_account_snapshot": snapshot_payload,
            "activity_coverage": activity_payload,
            "execution_ready": False,
            "order_submission_enabled": False,
            "supervised_order_submission_enabled": supervised_enabled,
            "autonomous_execution_enabled": False,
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
    supervised_enabled = any(
        item.get("supervised_order_submission_enabled") is True
        for item in session_results
    )
    return {
        "workspace_id": str(workspace_id),
        "checked_at": checked_at.isoformat(),
        "halted": halted,
        "execution_ready": False,
        "order_submission_enabled": False,
        "supervised_order_submission_enabled": supervised_enabled,
        "autonomous_execution_enabled": False,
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


_ORDER_ACTIVE_STATES = {
    ExecutionState.AWAITING_APPROVAL,
    ExecutionState.APPROVED,
    ExecutionState.SUBMITTING,
    ExecutionState.UNKNOWN,
    ExecutionState.SUBMITTED,
    ExecutionState.PARTIALLY_FILLED,
}
_ORDER_ATTEMPT_STATES = {
    ExecutionState.SUBMITTING,
    ExecutionState.UNKNOWN,
    ExecutionState.SUBMITTED,
    ExecutionState.PARTIALLY_FILLED,
    ExecutionState.FILLED,
    ExecutionState.CANCELLED,
    ExecutionState.REJECTED,
}


def _session_and_connection(
    db: Session,
    *,
    workspace_id: UUID,
    connection_id: UUID,
) -> tuple[StoredExecutionSession, StoredExchangeConnection, StoredExchangeAccountSnapshot]:
    """Resolve an active, account-bound BTC/USDT Testnet session."""
    session_record = db.scalar(
        select(StoredExecutionSession)
        .where(
            StoredExecutionSession.workspace_id == workspace_id,
            StoredExecutionSession.connection_id == connection_id,
            StoredExecutionSession.status == "active",
        )
        .order_by(StoredExecutionSession.started_at.desc())
        .with_for_update()
    )
    if session_record is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "active_execution_session_required"},
        )
    connection = db.scalar(
        select(StoredExchangeConnection).where(
            StoredExchangeConnection.id == connection_id,
            StoredExchangeConnection.workspace_id == workspace_id,
        )
    )
    if (
        connection is None
        or connection.exchange != "binance_spot"
        or connection.status != "connected"
        or connection.revoked_at is not None
        or not connection.credential_ciphertext
        or connection.credential_fingerprint != session_record.credential_fingerprint
        or connection.permission_summary.get("environment") != "testnet"
        or session_record.exchange != "binance_spot"
        or session_record.environment != "testnet"
        or session_record.quote_currency != "USDT"
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "active_binance_testnet_connection_required"},
        )
    if tuple(_INITIAL_ALLOWED_INSTRUMENTS) != ("BTC/USDT",):
        raise HTTPException(
            status_code=503,
            detail={"code": "initial_instrument_policy_misconfigured"},
        )
    opening_snapshot = db.get(
        StoredExchangeAccountSnapshot,
        session_record.baseline_snapshot_id,
    )
    if (
        opening_snapshot is None
        or opening_snapshot.workspace_id != workspace_id
        or opening_snapshot.connection_id != connection_id
        or opening_snapshot.exchange != "binance_spot"
        or opening_snapshot.content_hash != session_record.baseline_snapshot_hash
        or opening_snapshot.content_hash != _session_snapshot_hash(
            workspace_id,
            connection_id,
            "binance_spot",
            _readiness_utc(opening_snapshot.captured_at),
            opening_snapshot.payload,
        )
        or opening_snapshot.payload.get("capture_kind") != "execution_session_baseline"
        or tuple(opening_snapshot.payload.get("allowed_instrument_ids") or ())
        != _INITIAL_ALLOWED_INSTRUMENTS
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_baseline_integrity_failed"},
        )
    _require_initial_session_asset_scope(
        opening_snapshot.payload.get("assets"),
        field_name="execution session opening assets",
    )
    return session_record, connection, opening_snapshot


def _current_utc_baseline(
    db: Session,
    *,
    workspace_id: UUID,
    connection: StoredExchangeConnection,
) -> tuple[StoredDailyAccountBaseline, StoredExchangeAccountSnapshot]:
    """Return the current credential-bound UTC baseline after integrity checks."""
    now = datetime.now(UTC)
    baseline = db.scalar(
        select(StoredDailyAccountBaseline).where(
            StoredDailyAccountBaseline.workspace_id == workspace_id,
            StoredDailyAccountBaseline.connection_id == connection.id,
            StoredDailyAccountBaseline.utc_date == now.date(),
        )
    )
    if baseline is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "utc_daily_baseline_missing",
                "message": "A verified UTC-day opening baseline is required before order preview.",
            },
        )
    source = db.get(StoredExchangeAccountSnapshot, baseline.source_snapshot_id)
    source_valid = (
        source is not None
        and source.workspace_id == workspace_id
        and source.connection_id == connection.id
        and source.exchange == "binance_spot"
        and source.payload.get("capture_kind") == "scheduled_utc_daily_baseline"
        and source.content_hash == baseline.source_snapshot_hash
        and source.content_hash == _session_snapshot_hash(
            workspace_id,
            connection.id,
            "binance_spot",
            _readiness_utc(source.captured_at),
            source.payload,
        )
    )
    expected_hash = _baseline_hash(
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
    if (
        not source_valid
        or baseline.content_hash != expected_hash
        or baseline.exchange != "binance_spot"
        or baseline.environment != "testnet"
        or baseline.credential_fingerprint != connection.credential_fingerprint
        or baseline.quote_currency != "USDT"
        or baseline.utc_date != now.date()
        or not isinstance(source.payload.get("risk_valuation"), dict)
        or source.payload["risk_valuation"].get("status") != "available"
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "utc_daily_baseline_invalid"},
        )
    return baseline, source


def _latest_activity_evidence(
    db: Session,
    *,
    workspace_id: UUID,
    session_record: StoredExecutionSession,
    connection: StoredExchangeConnection,
    baseline: StoredDailyAccountBaseline,
) -> tuple[StoredExchangeAccountSnapshot, dict[str, object], list[dict[str, object]], list[dict[str, object]], tuple[datetime, ...]]:
    """Load the just-reconciled BTCUSDT order/fill set and validate its coverage."""
    rows = db.scalars(
        select(StoredExchangeAccountSnapshot)
        .where(
            StoredExchangeAccountSnapshot.workspace_id == workspace_id,
            StoredExchangeAccountSnapshot.connection_id == connection.id,
            StoredExchangeAccountSnapshot.exchange == "binance_spot",
        )
        .order_by(StoredExchangeAccountSnapshot.captured_at.desc())
        .limit(20)
    ).all()
    latest = next(
        (
            row for row in rows
            if row.payload.get("capture_kind") == "execution_session_activity_evidence"
            and isinstance(row.payload.get("activity_coverage"), dict)
            and row.payload["activity_coverage"].get("session_id") == str(session_record.id)
        ),
        None,
    )
    if latest is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "btc_usdt_activity_evidence_missing"},
        )
    captured_at = _readiness_utc(latest.captured_at)
    age_seconds = (datetime.now(UTC) - captured_at).total_seconds()
    if (
        age_seconds < 0
        or age_seconds > 60
        or latest.content_hash != _session_snapshot_hash(
            workspace_id,
            connection.id,
            "binance_spot",
            captured_at,
            latest.payload,
        )
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "btc_usdt_activity_evidence_stale_or_corrupt"},
        )
    payload = latest.payload
    coverage = payload.get("activity_coverage")
    if not isinstance(coverage, dict):
        raise HTTPException(
            status_code=409,
            detail={"code": "btc_usdt_activity_coverage_missing"},
        )
    raw_daily_loss = coverage.get("daily_loss")
    raw_orders_today = coverage.get("orders_today")
    try:
        daily_loss = Decimal(str(raw_daily_loss))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(
            status_code=409,
            detail={"code": "btc_usdt_daily_loss_unavailable"},
        ) from None
    if (
        not daily_loss.is_finite()
        or daily_loss < 0
        or isinstance(raw_orders_today, bool)
        or not isinstance(raw_orders_today, int)
        or raw_orders_today < 0
        or coverage.get("status") != "complete"
        or coverage.get("risk_evidence_available") is not True
        or coverage.get("scope") != "atlas_allowed_spot_instruments"
        or coverage.get("session_id") != str(session_record.id)
        or coverage.get("connection_id") != str(connection.id)
        or coverage.get("credential_fingerprint") != connection.credential_fingerprint
        or coverage.get("baseline_id") != str(baseline.id)
        or coverage.get("baseline_source_snapshot_hash") != baseline.source_snapshot_hash
        or coverage.get("required_symbols") != ["BTCUSDT"]
        or coverage.get("missing_symbols") != []
        or coverage.get("incomplete_symbols") != []
        or coverage.get("balance_differences") != []
        or coverage.get("rejection_codes") != []
        or coverage.get("orders_complete") is not True
        or coverage.get("fills_complete") is not True
        or payload.get("activity_scope") != "atlas_allowed_spot_instruments"
        or payload.get("allowed_instrument_ids") != ["BTC/USDT"]
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "btc_usdt_activity_evidence_incomplete",
                "message": "Complete, credential-bound BTC/USDT UTC-day order/fill history and balance reconciliation are required.",
            },
        )
    raw_coverage_time = coverage.get("captured_at")
    try:
        parsed_coverage_time = (
            datetime.fromisoformat(raw_coverage_time)
            if isinstance(raw_coverage_time, str)
            else None
        )
    except ValueError:
        parsed_coverage_time = None
    window_start_ms = coverage.get("window_start_ms")
    window_end_ms = coverage.get("window_end_ms")
    if (
        parsed_coverage_time is None
        or parsed_coverage_time.tzinfo is None
        or _readiness_utc(parsed_coverage_time) != captured_at
        or isinstance(window_start_ms, bool)
        or not isinstance(window_start_ms, int)
        or isinstance(window_end_ms, bool)
        or not isinstance(window_end_ms, int)
        or window_end_ms != int(captured_at.timestamp() * 1000)
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "btc_usdt_activity_window_invalid"},
        )
    evidence_rows = payload.get("activity_evidence")
    if not isinstance(evidence_rows, list) or len(evidence_rows) != 1:
        raise HTTPException(
            status_code=409,
            detail={"code": "btc_usdt_activity_records_missing"},
        )
    evidence = evidence_rows[0]
    if not isinstance(evidence, dict) or evidence.get("symbol") != "BTCUSDT":
        raise HTTPException(
            status_code=409,
            detail={"code": "btc_usdt_activity_records_invalid"},
        )
    orders = evidence.get("orders")
    fills = evidence.get("fills")
    if not isinstance(orders, list) or not isinstance(fills, list) or len(orders) != raw_orders_today:
        raise HTTPException(
            status_code=409,
            detail={"code": "btc_usdt_activity_record_count_mismatch"},
        )
    order_times: list[datetime] = []
    for row in orders:
        if not isinstance(row, dict) or row.get("symbol") != "BTCUSDT":
            raise HTTPException(
                status_code=409,
                detail={"code": "btc_usdt_order_history_invalid"},
            )
        value = row.get("time")
        if isinstance(value, bool) or not isinstance(value, int) or not window_start_ms <= value <= window_end_ms:
            raise HTTPException(
                status_code=409,
                detail={"code": "btc_usdt_order_timestamp_invalid"},
            )
        order_times.append(datetime.fromtimestamp(value / 1000, tz=UTC))
    for row in fills:
        if not isinstance(row, dict) or row.get("symbol") != "BTCUSDT":
            raise HTTPException(
                status_code=409,
                detail={"code": "btc_usdt_fill_history_invalid"},
            )
    return latest, coverage, orders, fills, tuple(order_times)


def _build_btcusdt_order_pretrade(
    db: Session,
    *,
    request: Request,
    principal: AuthenticatedPrincipal,
    workspace_id: UUID,
    body: ExecutionOrderRequest,
) -> tuple[ExecutionRequest, PreTradeDecision, StoredExecutionSession, StoredExchangeConnection, dict[str, object], str]:
    """Refresh complete UTC-day evidence and derive a fresh BTC/USDT risk decision."""
    if body.instrument_id != "BTC/USDT":
        raise HTTPException(
            status_code=422,
            detail={"code": "instrument_outside_initial_testnet_scope"},
        )
    session_record, connection, _opening_snapshot = _session_and_connection(
        db,
        workspace_id=workspace_id,
        connection_id=body.connection_id,
    )

    # This host call refreshes signed account data, bounded allOrders/myTrades
    # pages, exact asset-delta reconciliation, and a credential-bound snapshot.
    refresh = refresh_execution_session_evidence(
        workspace_id,
        session_record.id,
        request,
        db,
        principal,
    )
    coverage_result = refresh.get("activity_coverage")
    if (
        not isinstance(coverage_result, dict)
        or coverage_result.get("status") != "complete"
        or coverage_result.get("risk_evidence_available") is not True
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "btc_usdt_daily_activity_not_reconciled",
                "message": "Atlas could not establish complete BTC/USDT UTC-day order/fill history and exact balance reconciliation. No order can be previewed or submitted.",
            },
        )

    readiness = read_execution_readiness(workspace_id, db, principal)
    session_readiness = next(
        (
            item for item in readiness.get("sessions", [])
            if isinstance(item, dict)
            and isinstance(item.get("session"), dict)
            and item["session"].get("id") == str(session_record.id)
        ),
        None,
    )
    if (
        not isinstance(session_readiness, dict)
        or session_readiness.get("supervised_order_submission_enabled") is not True
        or readiness.get("halted") is True
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "supervised_testnet_session_not_ready",
                "readiness_blockers": (
                    session_readiness.get("readiness_blockers", [])
                    if isinstance(session_readiness, dict) else []
                ),
            },
        )

    # Refresh committed an immutable account-activity snapshot. Re-read it and
    # verify its content hash before using the rows as risk context.
    baseline, _baseline_snapshot = _current_utc_baseline(
        db,
        workspace_id=workspace_id,
        connection=connection,
    )
    activity_snapshot, coverage, history_orders, history_fills, recent_order_times = (
        _latest_activity_evidence(
            db,
            workspace_id=workspace_id,
            session_record=session_record,
            connection=connection,
            baseline=baseline,
        )
    )

    settings: Settings = request.app.state.settings
    try:
        credentials = _decrypt_connection(connection, key=_encryption_key(settings))
        if credentials.get("api_environment", "production") != "testnet":
            raise HTTPException(
                status_code=409,
                detail={"code": "production_credentials_refused"},
            )
        clients = _clients_for("binance_spot", credentials)
        if not isinstance(clients.account, BinanceSpotClient):
            raise HTTPException(
                status_code=409,
                detail={"code": "unsupported_binance_testnet_client"},
            )
        client = clients.account
        _verify_exchange_permissions("binance_spot", clients)
        current_account = _read_account_snapshot(
            "binance_spot",
            clients,
            include_raw_binance_account=True,
        )
        raw_account = current_account.pop("_raw_account", None)
        account_observed_at = current_account.pop("_account_observed_at", None)
        if not isinstance(raw_account, dict) or not isinstance(account_observed_at, datetime):
            raise HTTPException(
                status_code=503,
                detail={"code": "signed_account_snapshot_unavailable"},
            )
        _require_initial_session_asset_scope(
            current_account.get("assets"),
            field_name="current account assets",
        )
        if current_account.get("open_orders"):
            raise HTTPException(
                status_code=409,
                detail={"code": "open_orders_must_be_cleared"},
            )
        if current_account.get("assets") != activity_snapshot.payload.get("assets"):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "account_changed_after_activity_reconciliation",
                    "message": "The current signed account balance differs from the reconciled BTC/USDT activity snapshot. Refresh and reconcile the account again.",
                },
            )
        symbol_pair = client.verify_spot_symbol_trading("BTCUSDT")
        if symbol_pair != ("BTC", "USDT"):
            raise HTTPException(
                status_code=409,
                detail={"code": "btc_usdt_not_currently_spot_trading"},
            )
        symbols = required_binance_spot_symbols(
            raw_account,
            instrument_id="BTC/USDT",
            quote_currency="USDT",
        )
        price_snapshot = client.fetch_spot_price_snapshot(symbols)
        captured_at = datetime.now(UTC)
        if (
            abs((captured_at - account_observed_at).total_seconds()) > 60
            or abs((captured_at - price_snapshot.retrieved_at).total_seconds()) > 60
        ):
            raise SpotValuationError("signed account and market marks are not contemporaneous")
        valuation = build_binance_spot_account_valuation(
            raw_account,
            price_snapshot,
            instrument_id="BTC/USDT",
            quote_currency="USDT",
            account_connection_id=str(connection.id),
            account_credential_fingerprint=connection.credential_fingerprint,
            now=captured_at,
            max_market_data_age_seconds=60,
        )
        exact_validation = client.test_spot_order(
            symbol="BTCUSDT",
            side=body.side.upper(),
            order_type=body.order_type.upper(),
            quantity=format(body.quantity, "f"),
            price=format(body.limit_price, "f") if body.limit_price is not None else None,
            time_in_force=body.time_in_force,
        )
    except HTTPException:
        raise
    except BinanceReadOnlyError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "testnet_order_validation_unavailable", "message": str(exc)},
        ) from exc
    except (SpotValuationError, ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_order_evidence_rejected", "message": str(exc)},
        ) from exc
    if (
        exact_validation.get("validated") is not True
        or exact_validation.get("matching_engine_submission") is not False
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_order_filter_validation_incomplete"},
        )

    # Require the UTC-day daily-loss value and order count from the reconciled
    # history; neither is inferred from a missing value.
    try:
        daily_loss = Decimal(str(coverage["daily_loss"]))
        orders_today = coverage["orders_today"]
        baseline_equity = Decimal(baseline.total_equity)
        if (
            not daily_loss.is_finite()
            or daily_loss < 0
            or isinstance(orders_today, bool)
            or not isinstance(orders_today, int)
            or orders_today != len(history_orders)
            or baseline_equity <= 0
        ):
            raise ValueError("daily activity risk values are incomplete")
    except (KeyError, InvalidOperation, TypeError, ValueError):
        raise HTTPException(
            status_code=409,
            detail={"code": "utc_daily_risk_values_unavailable"},
        ) from None

    service = _execution_service(request)
    persisted_orders = service.repository.list_orders(
        workspace_id=str(workspace_id),
        limit=500,
    )
    if len(persisted_orders) >= 500:
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_order_history_limit_reached"},
        )
    session_started = _readiness_utc(session_record.started_at)
    session_orders = [
        item for item in persisted_orders
        if item.account_connection_id == str(connection.id)
        and _readiness_utc(item.created_at) >= session_started
    ]
    unresolved = [
        item for item in session_orders
        if item.state in _ORDER_ACTIVE_STATES
    ]
    if unresolved:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "another_atlas_order_requires_resolution",
                "message": "Resolve the existing Atlas order before creating another one.",
                "order_id": unresolved[0].order_id,
                "state": unresolved[0].state.value,
            },
        )

    halt = db.get(StoredExecutionHalt, workspace_id)
    peak_equity = max(
        Decimal(session_record.peak_equity),
        baseline_equity,
        valuation.total_equity,
    )
    if peak_equity > Decimal(session_record.peak_equity):
        session_record.peak_equity = format(peak_equity, "f")
        db.flush()
    risk_context = build_binance_testnet_risk_context(
        valuation,
        session_start_equity=baseline_equity,
        peak_equity=peak_equity,
        recent_order_times=recent_order_times,
        manual_halt=bool(halt.halted) if halt is not None else False,
        manual_halt_reason=halt.reason if halt is not None and halt.halted else None,
        snapshot_id=str(activity_snapshot.id),
    )

    available_btc = valuation.available_position_quantity
    side = Side(body.side)
    if side is Side.SELL and available_btc < body.quantity:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "insufficient_available_btc",
                "message": "The requested sell quantity exceeds free BTC available in this verified Testnet account.",
                "available_btc": format(available_btc, "f"),
            },
        )
    proposal = TradeProposal(
        instrument_id="BTC/USDT",
        asset_class=AssetClass.CRYPTO,
        side=side,
        transaction_kind=TransactionKind.SPOT,
        cash_funded=True,
        borrowed_funds=False,
        leverage=False,
        interest_or_swap_charge=False,
        short_selling=False,
        ownership_confirmed=side is Side.SELL,
        possession_confirmed=side is Side.SELL,
    )
    reference_price = (
        body.limit_price
        if body.order_type == "limit"
        else valuation.current_price
    )
    intent = OrderIntent(
        intent_id=str(body.intent_id),
        proposal=proposal,
        quantity=body.quantity,
        quote_currency="USDT",
        strategy_id="manual",
        strategy_version="atlas-human-btcusdt-v1",
        proposed_at=captured_at,
        reference_price=reference_price,
    )
    execution_request = ExecutionRequest(
        intent=intent,
        order_type=OrderType(body.order_type),
        limit_price=body.limit_price,
        time_in_force=body.time_in_force,
    )
    decision = evaluate_pretrade(
        intent,
        None,
        RiskEngine(RiskConfig(max_market_data_age_seconds=60)),
        risk_context,
        decision_id=f"decision-{uuid4().hex}",
    )
    evidence: dict[str, object] = {
        "environment": "testnet",
        "session_id": str(session_record.id),
        "session_started_at": session_started.isoformat(),
        "connection_id": str(connection.id),
        "baseline_id": str(baseline.id),
        "baseline_hash": baseline.content_hash,
        "baseline_source_snapshot_hash": baseline.source_snapshot_hash,
        "baseline_at": _readiness_utc(baseline.baseline_at).isoformat(),
        "baseline_equity_usdt": format(baseline_equity, "f"),
        "daily_loss_from_reconciled_coverage": format(daily_loss, "f"),
        "orders_today_from_reconciled_coverage": orders_today,
        "activity_snapshot_id": str(activity_snapshot.id),
        "activity_snapshot_hash": activity_snapshot.content_hash,
        "activity_captured_at": _readiness_utc(activity_snapshot.captured_at).isoformat(),
        "activity_window_start_ms": coverage["window_start_ms"],
        "activity_window_end_ms": coverage["window_end_ms"],
        "activity_order_count": len(history_orders),
        "activity_fill_count": len(history_fills),
        "activity_orders": [
            {
                "order_id": str(row.get("orderId")),
                "time_ms": row.get("time"),
                "side": row.get("side"),
                "status": row.get("status"),
                "orig_qty": row.get("origQty"),
                "executed_qty": row.get("executedQty"),
            }
            for row in history_orders
        ],
        "activity_fills": [
            {
                "trade_id": str(row.get("id")),
                "order_id": str(row.get("orderId")),
                "time_ms": row.get("time"),
                "qty": row.get("qty"),
                "quote_qty": row.get("quoteQty"),
                "commission": row.get("commission"),
                "commission_asset": row.get("commissionAsset"),
            }
            for row in history_fills
        ],
        "current_account_observed_at": _readiness_utc(account_observed_at).isoformat(),
        "market_data_at": valuation.market_data_at.isoformat(),
        "current_equity_usdt": format(valuation.total_equity, "f"),
        "daily_loss_from_current_mark": format(
            max(Decimal("0"), (baseline_equity - valuation.total_equity) / baseline_equity),
            "f",
        ),
        "peak_equity_usdt": format(peak_equity, "f"),
        "available_quote_balance_usdt": format(valuation.available_quote_balance, "f"),
        "available_btc": format(available_btc, "f"),
        "current_position_btc": format(valuation.current_position_quantity, "f"),
        "gross_exposure_usdt": format(valuation.current_gross_exposure, "f"),
        "market_prices": {
            symbol: format(price, "f")
            for symbol, price in price_snapshot.prices
        },
        "exact_order_validation": exact_validation,
        "account_assets": current_account["assets"],
        "autonomous_execution_enabled": False,
    }
    preview_fingerprint = _preview_confirmation_fingerprint(
        execution_request,
        decision,
        evidence,
    )
    return (
        execution_request,
        decision,
        session_record,
        connection,
        evidence,
        preview_fingerprint,
    )


def _account_bound_testnet_adapter(
    db: Session,
    *,
    request: Request,
    workspace_id: UUID,
    record,
):
    """Rebuild a short-lived trusted adapter for the exact saved order account."""
    if (
        record.account_connection_id is None
        or record.account_credential_fingerprint is None
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_order_not_account_bound"},
        )
    try:
        connection_id = UUID(record.account_connection_id)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_order_account_binding_invalid"},
        ) from None
    connection = db.scalar(
        select(StoredExchangeConnection).where(
            StoredExchangeConnection.id == connection_id,
            StoredExchangeConnection.workspace_id == workspace_id,
        )
    )
    if (
        connection is None
        or connection.exchange != "binance_spot"
        or connection.credential_fingerprint != record.account_credential_fingerprint
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_order_account_identity_changed"},
        )
    return build_binance_testnet_adapter(
        db,
        settings=request.app.state.settings,
        workspace_id=workspace_id,
        connection_id=connection_id,
    )


def _same_idempotent_order(record, body: ExecutionOrderRequest) -> bool:
    try:
        saved = json.loads(record.request_json)
        return (
            record.account_connection_id == str(body.connection_id)
            and saved.get("intent_id") == str(body.intent_id)
            and saved.get("instrument_id") == body.instrument_id
            and saved.get("side") == body.side
            and Decimal(str(saved.get("quantity"))) == body.quantity
            and saved.get("order_type") == body.order_type
            and (
                saved.get("limit_price") is None
                if body.limit_price is None
                else Decimal(str(saved.get("limit_price"))) == body.limit_price
            )
            and saved.get("time_in_force") == body.time_in_force
        )
    except (TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
        return False


def _preview_confirmation_fingerprint(
    execution_request: ExecutionRequest,
    decision: PreTradeDecision,
    evidence: dict[str, object],
) -> str:
    """Bind explicit confirmation to stable order terms and material risk values.

    Volatile evidence IDs and capture timestamps are deliberately excluded so
    an unchanged refreshed account can be confirmed. The full evidence payload
    remains independently fingerprinted in the persisted execution record.
    """
    intent = execution_request.intent
    proposal = intent.proposal
    payload = {
        "intent_id": intent.intent_id,
        "instrument_id": proposal.instrument_id,
        "side": proposal.side.value,
        "quantity": format(intent.quantity, "f"),
        "quote_currency": intent.quote_currency,
        "order_type": execution_request.order_type.value,
        "limit_price": (
            format(execution_request.limit_price, "f")
            if execution_request.limit_price is not None else None
        ),
        "time_in_force": execution_request.time_in_force,
        "allowed": decision.allowed,
        "compliance_code": decision.compliance_decision.code,
        "risk_rejection_codes": list(decision.risk_decision.rejection_codes),
        "account_connection_id": evidence["connection_id"],
        "session_id": evidence["session_id"],
        "daily_baseline_hash": evidence["baseline_hash"],
        "daily_loss": evidence["daily_loss_from_current_mark"],
        "orders_today": evidence["orders_today_from_reconciled_coverage"],
        "account_equity_usdt": evidence["current_equity_usdt"],
        "available_quote_balance_usdt": evidence["available_quote_balance_usdt"],
        "available_btc": evidence["available_btc"],
        "gross_exposure_usdt": evidence["gross_exposure_usdt"],
        "market_prices": evidence["market_prices"],
        "exact_order_validation": {
            "validated": evidence["exact_order_validation"].get("validated"),
            "matching_engine_submission": evidence["exact_order_validation"].get(
                "matching_engine_submission"
            ),
            "symbol": evidence["exact_order_validation"].get("symbol"),
            "side": evidence["exact_order_validation"].get("side"),
            "order_type": evidence["exact_order_validation"].get("order_type"),
            "quantity": evidence["exact_order_validation"].get("quantity"),
            "price": evidence["exact_order_validation"].get("price"),
        },
    }
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _execution_response(
    record,
    *,
    preview_fingerprint: str | None = None,
    duplicate: bool = False,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "order": _record_payload(record),
        "duplicate_request": duplicate,
    }
    if preview_fingerprint is not None:
        payload["preview_fingerprint"] = preview_fingerprint
    return payload


@router.post("/orders/preview")
def preview_btcusdt_testnet_order(
    workspace_id: UUID,
    body: ExecutionOrderRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Build a fresh, complete-evidence BTC/USDT Testnet order preview."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    if body.confirm is True or body.preview_fingerprint is not None:
        raise HTTPException(
            status_code=422,
            detail={"code": "preview_request_must_not_confirm"},
        )
    try:
        execution_request, decision, session_record, connection, evidence, fingerprint = (
            _build_btcusdt_order_pretrade(
                db,
                request=request,
                principal=principal,
                workspace_id=workspace_id,
                body=body,
            )
        )
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "code": "btc_usdt_pretrade_evidence_rejected",
                "message": str(exc),
            },
        ) from exc
    return {
        "allowed": decision.allowed,
        "intent": execution_request.to_payload(),
        "pretrade": decision.to_payload(),
        "preview_fingerprint": fingerprint,
        "risk_evidence": {
            "environment": "testnet",
            "instrument_id": body.instrument_id,
            "current_equity_usdt": evidence["current_equity_usdt"],
            "baseline_equity_usdt": evidence["baseline_equity_usdt"],
            "daily_loss": evidence["daily_loss_from_current_mark"],
            "orders_today": evidence["orders_today_from_reconciled_coverage"],
            "reference_price": execution_request.intent.reference_price and format(
                execution_request.intent.reference_price,
                "f",
            ),
            "available_quote_balance_usdt": evidence["available_quote_balance_usdt"],
            "available_btc": evidence["available_btc"],
            "market_data_at": evidence["market_data_at"],
        },
        "session_id": str(session_record.id),
        "connection_id": str(connection.id),
        "execution_environment": "Binance Spot Testnet",
        "human_confirmation_required": True,
        "autonomous_execution_enabled": False,
    }


@router.post("/orders/execute")
def execute_btcusdt_testnet_order(
    workspace_id: UUID,
    body: ExecutionOrderRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Submit one BTC/USDT Testnet order after matching the explicit preview."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    if body.confirm is not True or body.preview_fingerprint is None:
        raise HTTPException(
            status_code=422,
            detail={"code": "explicit_preview_confirmation_required"},
        )
    service = _execution_service(request)

    existing = db.scalar(
        select(StoredExecutionOrder).where(
            StoredExecutionOrder.workspace_id == workspace_id,
            StoredExecutionOrder.intent_id == str(body.intent_id),
        )
    )
    if existing is not None:
        try:
            existing_record = service.repository.get(
                existing.order_id,
                workspace_id=str(workspace_id),
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Execution order not found") from None
        if not _same_idempotent_order(existing_record, body):
            raise HTTPException(
                status_code=409,
                detail={"code": "idempotency_key_reused_with_different_order"},
            )
        return _execution_response(existing_record, duplicate=True)

    proposal = None
    evidence: dict[str, object] | None = None
    try:
        execution_request, decision, session_record, connection, evidence, fingerprint = (
            _build_btcusdt_order_pretrade(
                db,
                request=request,
                principal=principal,
                workspace_id=workspace_id,
                body=body,
            )
        )
        if not hmac.compare_digest(body.preview_fingerprint, fingerprint):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "preview_evidence_changed",
                    "message": "The signed account, BTC/USDT marks or reconciled daily activity changed after preview. Review a fresh preview before confirming.",
                },
            )
        proposal = service.propose(
            execution_request,
            decision,
            workspace_id=str(workspace_id),
            account_connection_id=str(connection.id),
            account_credential_fingerprint=connection.credential_fingerprint,
            account_evidence=evidence,
            now=decision.evaluated_at,
        )
        db.commit()
        if not decision.allowed:
            blocked = service.repository.get(
                proposal.order_id,
                workspace_id=str(workspace_id),
            )
            return _execution_response(blocked)

        adapter = build_binance_testnet_adapter(
            db,
            settings=request.app.state.settings,
            workspace_id=workspace_id,
            connection_id=connection.id,
        )
        service.approve(
            proposal.order_id,
            workspace_id=str(workspace_id),
            fingerprint=proposal.fingerprint,
            actor_id=str(principal.user_id),
            actor_type="human",
            account_connection_id=str(connection.id),
            account_credential_fingerprint=connection.credential_fingerprint,
            now=datetime.now(UTC),
        )
        submitted = service.submit(
            proposal.order_id,
            execution_request,
            decision,
            adapter,
            workspace_id=str(workspace_id),
            account_evidence=evidence,
            now=datetime.now(UTC),
        )
        db.commit()
        return _execution_response(submitted)
    except (ExecutionSubmissionUnknown, ExecutionFillReconciliationIncomplete) as exc:
        db.commit()
        if proposal is None:
            raise HTTPException(
                status_code=202,
                detail={"code": "execution_outcome_unknown", "message": str(exc)},
            ) from exc
        latest = service.repository.get(
            proposal.order_id,
            workspace_id=str(workspace_id),
        )
        return {
            **_execution_response(latest),
            "execution_outcome": "unknown_or_incompletely_reconciled",
            "message": "Do not submit again. Reconcile this Atlas order using its order ID.",
        }
    except HTTPException:
        db.rollback()
        raise
    except (ExecutionApprovalError, ExecutionHalted) as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_gate_rejected", "message": str(exc)},
        ) from exc
    except (BinanceReadOnlyError, SpotValuationError) as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_evidence_rejected", "message": str(exc)},
        ) from exc
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_request_rejected", "message": str(exc)},
        ) from exc


@router.post("/orders/{order_id}/reconcile")
def reconcile_btcusdt_testnet_order(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Reconcile an existing order by its stable Atlas client order ID; never resubmit."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _execution_service(request)
    try:
        record = service.repository.get(order_id, workspace_id=str(workspace_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="Execution order not found") from None
    adapter = _account_bound_testnet_adapter(
        db,
        request=request,
        workspace_id=workspace_id,
        record=record,
    )
    try:
        reconciled = service.reconcile(
            order_id,
            adapter,
            workspace_id=str(workspace_id),
        )
        db.commit()
        return _execution_response(reconciled)
    except (ExecutionSubmissionUnknown, ExecutionFillReconciliationIncomplete) as exc:
        db.rollback()
        latest = service.repository.get(order_id, workspace_id=str(workspace_id))
        return {
            **_execution_response(latest),
            "execution_outcome": "unknown_or_incompletely_reconciled",
            "message": str(exc),
        }


@router.post("/orders/{order_id}/cancel")
def cancel_btcusdt_testnet_order(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Human cancellation of an existing BTC/USDT Testnet order."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _execution_service(request)
    try:
        record = service.repository.get(order_id, workspace_id=str(workspace_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="Execution order not found") from None
    adapter = _account_bound_testnet_adapter(
        db,
        request=request,
        workspace_id=workspace_id,
        record=record,
    )
    try:
        cancelled = service.cancel(
            order_id,
            adapter,
            workspace_id=str(workspace_id),
            actor_id=str(principal.user_id),
            actor_type="human",
        )
        db.commit()
        return _execution_response(cancelled)
    except (ExecutionApprovalError, ExecutionHalted) as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_cancel_rejected", "message": str(exc)},
        ) from exc
    except (ExecutionSubmissionUnknown, ExecutionFillReconciliationIncomplete) as exc:
        db.rollback()
        latest = service.repository.get(order_id, workspace_id=str(workspace_id))
        return {
            **_execution_response(latest),
            "execution_outcome": "cancel_or_fill_reconciliation_incomplete",
            "message": str(exc),
        }
