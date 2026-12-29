"""Authenticated monitoring and operator controls for live execution."""

from __future__ import annotations

import hashlib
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
from atlas_quant.api.execution_adapters import build_binance_testnet_adapter
from atlas_quant.api.execution_risk import (
    SpotValuationError,
    build_binance_spot_account_valuation,
    build_binance_testnet_risk_context,
    required_binance_spot_symbols,
)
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
from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.execution.binance_readonly import BinanceReadOnlyError, BinanceSpotClient
from atlas_quant.execution.contracts import ExecutionRequest, ExecutionState, OrderType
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
    """One cash-funded crypto Spot order request; never accepts risk evidence."""

    model_config = ConfigDict(extra="forbid")

    intent_id: UUID
    connection_id: UUID
    instrument_id: str = Field(min_length=6, max_length=32)
    side: Literal["buy", "sell"]
    quantity: Decimal
    order_type: Literal["market", "limit"] = "market"
    limit_price: Decimal | None = None
    time_in_force: Literal["GTC", "IOC", "FOK"] = "GTC"
    confirm: bool = False

    @field_validator("instrument_id")
    @classmethod
    def normalize_instrument(cls, value: str) -> str:
        normalized = value.strip().upper()
        parts = normalized.split("/")
        if (
            len(parts) != 2
            or not all(part.isalnum() and 2 <= len(part) <= 12 for part in parts)
            or parts[0] == parts[1]
        ):
            raise ValueError("instrument_id must use BASE/QUOTE notation")
        return normalized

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
        "account_wide_activity_evidence_not_yet_bound_to_pretrade_risk",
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


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _request_fingerprint_fields(payload: dict[str, object]) -> dict[str, object]:
    """Return stable user-authored order terms, excluding server market evidence."""
    return {
        key: payload.get(key)
        for key in (
            "intent_id",
            "instrument_id",
            "side",
            "quantity",
            "quote_currency",
            "order_type",
            "limit_price",
            "time_in_force",
        )
    }


def _session_and_connection(
    db: Session,
    *,
    workspace_id: UUID,
    connection_id: UUID,
) -> tuple[StoredExecutionSession, StoredExchangeConnection, StoredExchangeAccountSnapshot]:
    session = db.scalar(
        select(StoredExecutionSession)
        .where(
            StoredExecutionSession.workspace_id == workspace_id,
            StoredExecutionSession.connection_id == connection_id,
            StoredExecutionSession.status == "active",
        )
        .order_by(StoredExecutionSession.started_at.desc())
        .with_for_update()
    )
    if session is None:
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
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "active_binance_testnet_connection_required"},
        )
    if (
        session.exchange != "binance_spot"
        or session.environment != "testnet"
        or connection.permission_summary.get("environment") != "testnet"
        or session.credential_fingerprint != connection.credential_fingerprint
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_account_identity_changed"},
        )
    baseline = db.get(StoredExchangeAccountSnapshot, session.baseline_snapshot_id)
    if (
        baseline is None
        or baseline.workspace_id != workspace_id
        or baseline.connection_id != connection_id
        or baseline.exchange != "binance_spot"
        or baseline.content_hash != session.baseline_snapshot_hash
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_baseline_integrity_failed"},
        )
    recalculated_hash = _session_snapshot_hash(
        workspace_id,
        connection_id,
        "binance_spot",
        _aware_utc(baseline.captured_at),
        baseline.payload,
    )
    if recalculated_hash != baseline.content_hash:
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_baseline_integrity_failed"},
        )
    if (
        not isinstance(baseline.payload.get("spot_symbol_universe"), list)
        or not baseline.payload.get("spot_symbol_universe")
        or not isinstance(baseline.payload.get("assets"), list)
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_baseline_evidence_incomplete"},
        )
    return session, connection, baseline


def _build_testnet_order_pretrade(
    db: Session,
    *,
    request: Request,
    workspace_id: UUID,
    body: ExecutionOrderRequest,
    now: datetime,
) -> tuple[ExecutionRequest, PreTradeDecision, StoredExecutionSession, StoredExchangeConnection, dict[str, object]]:
    """Build a fresh Testnet-only order and deterministic gates from host evidence."""
    session, connection, baseline = _session_and_connection(
        db,
        workspace_id=workspace_id,
        connection_id=body.connection_id,
    )
    base_asset, quote_currency = body.instrument_id.split("/")
    if quote_currency != session.quote_currency or quote_currency != "USDT":
        raise HTTPException(
            status_code=422,
            detail={
                "code": "session_quote_currency_mismatch",
                "message": f"This session supports {session.quote_currency}-quoted instruments only.",
            },
        )
    universe = {
        item.get("symbol"): (item.get("base_asset"), item.get("quote_asset"))
        for item in baseline.payload["spot_symbol_universe"]
        if isinstance(item, dict)
    }
    symbol = base_asset + quote_currency
    if universe.get(symbol) != (base_asset, quote_currency):
        raise HTTPException(
            status_code=409,
            detail={"code": "instrument_not_in_session_symbol_universe"},
        )

    settings: Settings = request.app.state.settings
    try:
        credentials = _decrypt_connection(connection, key=_encryption_key(settings))
        clients = _clients_for("binance_spot", credentials)
        if not isinstance(clients.account, BinanceSpotClient):
            raise HTTPException(status_code=409, detail={"code": "unsupported_execution_client"})
        client = clients.account
        _verify_exchange_permissions("binance_spot", clients)
        account = client.fetch_account()
        account_observed_at = datetime.now(UTC)
        current_universe = client.fetch_spot_symbol_universe()
        if current_universe.get(symbol) != (base_asset, quote_currency):
            raise HTTPException(
                status_code=409,
                detail={"code": "instrument_not_currently_spot_enabled"},
            )
        open_orders = client.fetch_open_orders()
    except HTTPException:
        raise
    except BinanceReadOnlyError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "testnet_account_evidence_unavailable", "message": str(exc)},
        ) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_account_evidence_rejected", "message": str(exc)},
        ) from exc

    if open_orders:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "unreconciled_exchange_orders_present",
                "message": "Resolve every open Binance Spot Testnet order before proposing another Atlas order.",
            },
        )

    try:
        symbols = required_binance_spot_symbols(
            account,
            instrument_id=body.instrument_id,
            quote_currency=quote_currency,
        )
        price_snapshot = client.fetch_spot_price_snapshot(symbols)
        captured_at = datetime.now(UTC)
        if (
            abs((account_observed_at - price_snapshot.retrieved_at).total_seconds()) > 60
            or abs((captured_at - account_observed_at).total_seconds()) > 60
        ):
            raise SpotValuationError("signed account and market evidence are not contemporaneous")
        valuation = build_binance_spot_account_valuation(
            account,
            price_snapshot,
            instrument_id=body.instrument_id,
            quote_currency=quote_currency,
            account_connection_id=str(connection.id),
            account_credential_fingerprint=connection.credential_fingerprint,
            now=captured_at,
            max_market_data_age_seconds=60,
        )
    except (SpotValuationError, BinanceReadOnlyError, ValueError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_risk_valuation_unavailable", "message": str(exc)},
        ) from exc

    service = _execution_service(request)
    orders = service.repository.list_orders(workspace_id=str(workspace_id), limit=500)
    if len(orders) >= 500:
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_order_history_limit_reached"},
        )
    session_started = _aware_utc(session.started_at)
    session_orders = [
        item for item in orders
        if item.account_connection_id == str(connection.id)
        and _aware_utc(item.created_at) >= session_started
    ]
    active = [item for item in session_orders if item.state in _ORDER_ACTIVE_STATES]
    if active:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "another_execution_order_requires_resolution",
                "message": "Resolve the existing Atlas order before submitting another order.",
                "order_id": active[0].order_id,
                "state": active[0].state.value,
            },
        )
    attempted = [
        _aware_utc(item.created_at)
        for item in session_orders
        if item.state in _ORDER_ATTEMPT_STATES
    ]
    halt = db.get(StoredExecutionHalt, workspace_id)
    session_start_equity = Decimal(session.baseline_equity)
    peak_equity = max(Decimal(session.peak_equity), valuation.total_equity)
    if peak_equity != Decimal(session.peak_equity):
        session.peak_equity = format(peak_equity, "f")
        db.flush()

    risk_context = build_binance_testnet_risk_context(
        valuation,
        session_start_equity=session_start_equity,
        peak_equity=peak_equity,
        recent_order_times=tuple(attempted),
        manual_halt=bool(halt.halted) if halt is not None else False,
        manual_halt_reason=halt.reason if halt is not None and halt.halted else None,
    )
    base_balance = next(
        (item for item in valuation.assets if item.asset == base_asset),
        None,
    )
    available_base = base_balance.available_quantity if base_balance is not None else Decimal("0")
    owned_and_possessed = available_base >= body.quantity
    side = Side(body.side)
    proposal = TradeProposal(
        instrument_id=body.instrument_id,
        asset_class=AssetClass.CRYPTO,
        side=side,
        transaction_kind=TransactionKind.SPOT,
        cash_funded=True,
        borrowed_funds=False,
        leverage=False,
        interest_or_swap_charge=False,
        short_selling=False,
        ownership_confirmed=owned_and_possessed if side is Side.SELL else False,
        possession_confirmed=owned_and_possessed,
    )
    reference_price = body.limit_price if body.order_type == "limit" else valuation.current_price
    intent = OrderIntent(
        intent_id=str(body.intent_id),
        proposal=proposal,
        quantity=body.quantity,
        quote_currency=quote_currency,
        strategy_id="manual",
        strategy_version="atlas-human-spot-v1",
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
    evidence = {
        "environment": "testnet",
        "session_id": str(session.id),
        "session_started_at": _aware_utc(session.started_at).isoformat(),
        "baseline_snapshot_hash": session.baseline_snapshot_hash,
        "account_connection_id": str(connection.id),
        "quote_currency": quote_currency,
        "instrument_id": body.instrument_id,
        "order_reference_price": format(reference_price, "f"),
        "current_market_mark": format(valuation.current_price, "f"),
        "account_observed_at": account_observed_at.isoformat(),
        "market_data_at": valuation.market_data_at.isoformat(),
        "account_equity": format(valuation.total_equity, "f"),
        "session_start_equity": format(session_start_equity, "f"),
        "peak_equity": format(peak_equity, "f"),
        "available_quote_balance": format(valuation.available_quote_balance, "f"),
        "available_base_quantity": format(available_base, "f"),
        "gross_exposure": format(valuation.current_gross_exposure, "f"),
        "asset_valuation": [
            {
                "asset": item.asset,
                "available_quantity": format(item.available_quantity, "f"),
                "locked_quantity": format(item.locked_quantity, "f"),
                "unit_price": format(item.unit_price, "f"),
                "available_value": format(item.available_value, "f"),
                "total_value": format(item.total_value, "f"),
            }
            for item in valuation.assets
        ],
        "market_prices": {
            symbol: format(price, "f")
            for symbol, price in price_snapshot.prices
        },
        "exclusive_atlas_control_acknowledged": True,
        "daily_loss_scope": "session_start_equity_only",
        "daily_activity_history": "not_established; agent and mandate execution remain disabled",
    }
    return execution_request, decision, session, connection, evidence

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
        connection_active = (
            connection is not None
            and connection.status == "connected"
            and connection.revoked_at is None
            and bool(connection.credential_ciphertext)
        )
        connection_identity_matches = (
            connection_active
            and connection.credential_fingerprint == session_record.credential_fingerprint
        )
        if not connection_active:
            blockers.append({
                "code": "exchange_connection_inactive",
                "message": "The session's exchange connection is missing, revoked or inactive.",
            })
        elif not connection_identity_matches:
            blockers.append({
                "code": "exchange_credentials_changed",
                "message": "The connected exchange credentials no longer match the session approval.",
            })
        session_environment_valid = (
            session_record.exchange == "binance_spot"
            and session_record.environment == "testnet"
        )
        if not session_environment_valid:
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
        supervised_snapshot_valid = False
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
            supervised_snapshot_valid = (
                0 <= age_seconds <= 60
                and snapshot_identity_valid
                and registry_available
                and open_order_count == 0
            )
            snapshot_payload = {
                "status": (
                    "fresh" if supervised_snapshot_valid else "stale_or_incomplete"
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
            "message": "Complete account-wide order and fill history is not yet persisted and reconciled for this session; autonomous execution remains disabled.",
        })
        supervised_ordering_available = (
            not halted
            and connection_identity_matches
            and session_environment_valid
            and opening_snapshot_valid
            and supervised_snapshot_valid
        )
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
            "order_submission_enabled": supervised_ordering_available,
            "autonomous_execution_enabled": False,
            "supervised_testnet_ordering_available": supervised_ordering_available,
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
        "order_submission_enabled": any(
            bool(item.get("supervised_testnet_ordering_available"))
            for item in session_results
        ),
        "autonomous_execution_enabled": False,
        "production_order_submission_enabled": False,
        "order_submission_mode": (
            "supervised_binance_spot_testnet_only"
            if any(bool(item.get("supervised_testnet_ordering_available")) for item in session_results)
            else "disabled"
        ),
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


def _account_bound_testnet_adapter(
    db: Session,
    *,
    request: Request,
    workspace_id: UUID,
    record,
):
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
                (saved.get("limit_price") is None and body.limit_price is None)
                or Decimal(str(saved.get("limit_price"))) == body.limit_price
            )
            and saved.get("time_in_force") == body.time_in_force
        )
    except (TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
        return False


def _execution_response(record, *, evidence=None, duplicate: bool = False) -> dict[str, object]:
    payload: dict[str, object] = {
        "order": _record_payload(record),
        "duplicate_request": duplicate,
    }
    if evidence is not None:
        payload["risk_evidence"] = evidence
    return payload


@router.post("/orders/preview")
def preview_execution_order(
    workspace_id: UUID,
    body: ExecutionOrderRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Preview a cash-funded Binance Spot Testnet order without persisting or submitting it."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    try:
        execution_request, decision, session, connection, evidence = _build_testnet_order_pretrade(
            db,
            request=request,
            workspace_id=workspace_id,
            body=body,
            now=datetime.now(UTC),
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_pretrade_evidence_rejected", "message": str(exc)},
        ) from exc
    db.commit()
    return {
        "allowed": decision.allowed,
        "intent": execution_request.to_payload(),
        "pretrade": decision.to_payload(),
        "risk_evidence": evidence,
        "session_id": str(session.id),
        "connection_id": str(connection.id),
        "execution_environment": "Binance Spot Testnet",
        "human_confirmation_required": True,
        "autonomous_execution_enabled": False,
    }


@router.post("/orders/execute")
def execute_testnet_order(
    workspace_id: UUID,
    body: ExecutionOrderRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Execute one freshly revalidated Binance Testnet order on an explicit human action."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    if body.confirm is not True:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "explicit_order_confirmation_required",
                "message": "Set confirm=true only from the user's explicit Place order action.",
            },
        )

    service = _execution_service(request)
    existing = db.scalar(
        select(StoredExecutionOrder).where(
            StoredExecutionOrder.workspace_id == workspace_id,
            StoredExecutionOrder.intent_id == str(body.intent_id),
        )
    )
    if existing is not None:
        existing_record = service.repository.get(
            existing.order_id,
            workspace_id=str(workspace_id),
        )
        if not _same_idempotent_order(existing_record, body):
            raise HTTPException(
                status_code=409,
                detail={"code": "idempotency_key_reused_with_different_order"},
            )
        return _execution_response(existing_record, duplicate=True)

    try:
        execution_request, decision, _session, connection, evidence = _build_testnet_order_pretrade(
            db,
            request=request,
            workspace_id=workspace_id,
            body=body,
            now=datetime.now(UTC),
        )
        adapter = None
        if decision.allowed:
            # Reverify the Testnet write capability before recording approval.
            adapter = build_binance_testnet_adapter(
                db,
                settings=request.app.state.settings,
                workspace_id=workspace_id,
                connection_id=connection.id,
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
            return _execution_response(blocked, evidence=evidence)

        # The POST itself is the authenticated human's explicit approval action.
        # The credential/account binding is persisted before broker submission.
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
        return _execution_response(submitted, evidence=evidence)
    except (ExecutionSubmissionUnknown, ExecutionFillReconciliationIncomplete) as exc:
        db.commit()
        try:
            latest = service.repository.get(
                str(getattr(exc, "order_id", "")) or proposal.order_id,
                workspace_id=str(workspace_id),
            )
        except (KeyError, UnboundLocalError):
            raise HTTPException(
                status_code=202,
                detail={"code": "execution_outcome_unknown", "message": str(exc)},
            ) from exc
        return {
            **_execution_response(latest, evidence=evidence if "evidence" in locals() else None),
            "execution_outcome": "unknown_or_incompletely_reconciled",
            "message": "Do not submit again. Reconcile this order using its Atlas order ID.",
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


@router.post("/orders/{order_id}/reconcile")
def reconcile_execution_order(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Reconcile by Atlas's stable client order ID; this route never resubmits."""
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
def cancel_execution_order(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Human-initiated cancellation of the remaining unfilled Testnet order quantity."""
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
