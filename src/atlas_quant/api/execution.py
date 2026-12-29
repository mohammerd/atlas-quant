"""Authenticated monitoring and operator controls for live execution."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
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
from atlas_quant.api.daily_account_baselines import _baseline_hash
from atlas_quant.api.execution_adapters import build_binance_testnet_adapter
from atlas_quant.api.execution_risk import (
    BinanceSpotAccountValuation,
    SpotAssetValuation,
    build_binance_testnet_risk_context,
)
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
from atlas_quant.execution.binance_history import fetch_binance_spot_activity_window
from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.execution.contracts import ExecutionRequest, OrderType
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
from atlas_quant.paper.risk import RiskEngine
from atlas_quant.execution.postgres_repository import PostgreSQLExecutionRepository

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


def _session_payload(record: StoredExecutionSession) -> dict[str, object]:
    blockers = [
        "allowed_instrument_activity_coverage_not_yet_established",
        "authenticated_order_lifecycle_routes_not_yet_enabled",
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





class ExecutionProposalRequest(BaseModel):
    """Client-supplied order terms only; account and risk data remain host-derived."""

    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    side: Side
    quantity: str = Field(min_length=1, max_length=80, strict=True)
    order_type: OrderType = OrderType.MARKET
    limit_price: str | None = Field(default=None, min_length=1, max_length=80, strict=True)
    time_in_force: Literal["GTC", "IOC", "FOK"] = "GTC"
    ownership_confirmed: bool = False
    possession_confirmed: bool = False

    @field_validator("quantity", "limit_price")
    @classmethod
    def validate_decimal_strings(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip() or isinstance(value, (int, float)):
            raise ValueError("order amounts must be exact decimal strings")
        try:
            parsed = Decimal(value)
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("order amounts must be exact decimal strings") from None
        if not parsed.is_finite() or parsed <= 0:
            raise ValueError("order amounts must be finite and positive")
        return value.strip()


class ExecutionApprovalRequest(BaseModel):
    """Explicit confirmation from the signed-in human operator."""

    model_config = ConfigDict(extra="forbid")
    approval_confirmation: Literal[True]


def _stored_decimal(value: object, field: str, *, allow_zero: bool = False) -> Decimal:
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(
            status_code=409,
            detail={"code": "trusted_execution_evidence_invalid", "message": f"{field} is unavailable."},
        )
    try:
        parsed = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(
            status_code=409,
            detail={"code": "trusted_execution_evidence_invalid", "message": f"{field} is malformed."},
        ) from None
    if not parsed.is_finite() or parsed < 0 or (not allow_zero and parsed == 0):
        raise HTTPException(
            status_code=409,
            detail={"code": "trusted_execution_evidence_invalid", "message": f"{field} is not a valid positive amount."},
        )
    return parsed


def _stored_utc(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise HTTPException(
            status_code=409,
            detail={"code": "trusted_execution_evidence_invalid", "message": f"{field} timestamp is unavailable."},
        )
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(
            status_code=409,
            detail={"code": "trusted_execution_evidence_invalid", "message": f"{field} timestamp is malformed."},
        ) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "trusted_execution_evidence_invalid", "message": f"{field} timestamp must include a timezone."},
        )
    return parsed.astimezone(UTC)


def _load_trusted_execution_context(
    db: Session,
    *,
    workspace_id: UUID,
    connection_id: UUID,
    checked_at: datetime,
) -> tuple[
    RiskContext,
    StoredExecutionSession,
    StoredExchangeConnection,
    StoredExchangeAccountSnapshot,
]:
    """Reconstruct live risk state exclusively from a fresh, hash-verified snapshot."""
    session_record = db.scalar(
        select(StoredExecutionSession)
        .where(
            StoredExecutionSession.workspace_id == workspace_id,
            StoredExecutionSession.connection_id == connection_id,
            StoredExecutionSession.status == "active",
        )
        .with_for_update()
    )
    if session_record is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "active_execution_session_required"},
        )
    if session_record.exchange != "binance_spot" or session_record.environment != "testnet":
        raise HTTPException(
            status_code=409,
            detail={"code": "unsupported_execution_environment"},
        )

    connection = db.scalar(
        select(StoredExchangeConnection)
        .where(
            StoredExchangeConnection.id == connection_id,
            StoredExchangeConnection.workspace_id == workspace_id,
        )
        .with_for_update()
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
            detail={"code": "exchange_connection_inactive"},
        )
    if connection.credential_fingerprint != session_record.credential_fingerprint:
        raise HTTPException(
            status_code=409,
            detail={"code": "exchange_credentials_changed"},
        )

    snapshot = db.scalar(
        select(StoredExchangeAccountSnapshot)
        .where(
            StoredExchangeAccountSnapshot.workspace_id == workspace_id,
            StoredExchangeAccountSnapshot.connection_id == connection_id,
        )
        .order_by(
            StoredExchangeAccountSnapshot.captured_at.desc(),
            StoredExchangeAccountSnapshot.id.desc(),
        )
        .limit(1)
    )
    if snapshot is None:
        raise HTTPException(status_code=409, detail={"code": "account_activity_evidence_missing"})
    opening_snapshot = db.get(StoredExchangeAccountSnapshot, session_record.baseline_snapshot_id)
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
        or opening_snapshot.payload.get("allowed_instrument_ids") != list(_INITIAL_ALLOWED_INSTRUMENTS)
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_opening_snapshot_invalid"},
        )
    captured_at = _readiness_utc(snapshot.captured_at)
    age_seconds = (checked_at.astimezone(UTC) - captured_at).total_seconds()
    payload = snapshot.payload if isinstance(snapshot.payload, dict) else {}
    if (
        age_seconds < 0
        or age_seconds > 60
        or snapshot.exchange != "binance_spot"
        or snapshot.content_hash != _session_snapshot_hash(
            workspace_id,
            connection_id,
            "binance_spot",
            captured_at,
            payload,
        )
        or payload.get("capture_kind") != "execution_session_activity_evidence"
        or payload.get("activity_scope") != "atlas_allowed_spot_instruments"
        or payload.get("allowed_instrument_ids") != list(_INITIAL_ALLOWED_INSTRUMENTS)
        or payload.get("open_orders") != []
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "account_activity_evidence_stale_or_invalid",
                "message": "Refresh the BTC/USDT Testnet session evidence before proposing or submitting an order.",
            },
        )

    coverage = payload.get("activity_coverage")
    risk_payload = payload.get("risk_valuation")
    activity_rows = payload.get("activity_evidence")
    if (
        not isinstance(coverage, dict)
        or coverage.get("status") != "complete"
        or coverage.get("risk_evidence_available") is not True
        or coverage.get("scope") != "atlas_allowed_spot_instruments"
        or coverage.get("required_symbols") != ["BTCUSDT"]
        or coverage.get("session_id") != str(session_record.id)
        or coverage.get("connection_id") != str(connection_id)
        or coverage.get("credential_fingerprint") != connection.credential_fingerprint
        or coverage.get("missing_symbols") != []
        or coverage.get("incomplete_symbols") != []
        or coverage.get("balance_differences") != []
        or coverage.get("rejection_codes") != []
        or coverage.get("orders_complete") is not True
        or coverage.get("fills_complete") is not True
        or coverage.get("unresolved_order_windows") != []
        or coverage.get("unresolved_fill_windows") != []
        or coverage.get("captured_at") != captured_at.isoformat()
        or coverage.get("baseline_id") != str(baseline.id)
        or coverage.get("baseline_source_snapshot_hash") != baseline.source_snapshot_hash
        or coverage.get("window_start_ms") != int(_readiness_utc(baseline.baseline_at).timestamp() * 1000)
        or coverage.get("window_end_ms") != int(captured_at.timestamp() * 1000)
        or payload.get("environment") != "testnet"
        or not isinstance(risk_payload, dict)
        or risk_payload.get("status") != "available"
        or risk_payload.get("environment") != "testnet"
        or risk_payload.get("account_connection_id") != str(connection_id)
        or risk_payload.get("account_credential_fingerprint") != connection.credential_fingerprint
        or risk_payload.get("quote_currency") != "USDT"
        or risk_payload.get("anchor_instrument_id") != "BTC/USDT"
        or not isinstance(activity_rows, list)
        or len(activity_rows) != 1
        or not isinstance(activity_rows[0], dict)
        or activity_rows[0].get("symbol") != "BTCUSDT"
        or not isinstance(activity_rows[0].get("orders"), list)
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "account_activity_evidence_incomplete"},
        )

    baseline = db.scalar(
        select(StoredDailyAccountBaseline).where(
            StoredDailyAccountBaseline.workspace_id == workspace_id,
            StoredDailyAccountBaseline.connection_id == connection_id,
            StoredDailyAccountBaseline.utc_date == checked_at.astimezone(UTC).date(),
        )
    )
    if baseline is None:
        raise HTTPException(status_code=409, detail={"code": "utc_daily_baseline_missing"})
    baseline_snapshot = db.get(StoredExchangeAccountSnapshot, baseline.source_snapshot_id)
    baseline_snapshot_valid = (
        baseline_snapshot is not None
        and baseline_snapshot.workspace_id == workspace_id
        and baseline_snapshot.connection_id == connection_id
        and baseline_snapshot.exchange == "binance_spot"
        and baseline_snapshot.payload.get("capture_kind") == "scheduled_utc_daily_baseline"
        and baseline_snapshot.content_hash == baseline.source_snapshot_hash
        and baseline_snapshot.content_hash == _session_snapshot_hash(
            workspace_id,
            connection_id,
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
        not baseline_snapshot_valid
        or not baseline_hash_valid
        or baseline.exchange != "binance_spot"
        or baseline.environment != "testnet"
        or baseline.credential_fingerprint != connection.credential_fingerprint
        or baseline.quote_currency != "USDT"
        or not isinstance(baseline_snapshot.payload.get("risk_valuation"), dict)
        or baseline_snapshot.payload["risk_valuation"].get("status") != "available"
        or baseline_snapshot.payload["risk_valuation"].get("account_connection_id") != str(connection_id)
        or baseline_snapshot.payload["risk_valuation"].get("account_credential_fingerprint") != connection.credential_fingerprint
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "utc_daily_baseline_invalid"},
        )

    raw_orders = activity_rows[0]["orders"]
    if not all(isinstance(row, dict) for row in raw_orders):
        raise HTTPException(
            status_code=409,
            detail={"code": "account_activity_order_history_invalid"},
        )
    seen_order_ids: set[str] = set()
    recent_order_times: list[datetime] = []
    window_start_ms = coverage.get("window_start_ms")
    window_end_ms = coverage.get("window_end_ms")
    if (
        not isinstance(window_start_ms, int)
        or isinstance(window_start_ms, bool)
        or not isinstance(window_end_ms, int)
        or isinstance(window_end_ms, bool)
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "account_activity_window_invalid"},
        )
    for order in raw_orders:
        order_id = order.get("orderId")
        order_time = order.get("time")
        if (
            order_id is None
            or isinstance(order_time, bool)
            or not isinstance(order_time, int)
            or not window_start_ms <= order_time <= window_end_ms
        ):
            raise HTTPException(
                status_code=409,
                detail={"code": "account_activity_order_history_invalid"},
            )
        normalized_id = str(order_id)
        if normalized_id in seen_order_ids:
            raise HTTPException(
                status_code=409,
                detail={"code": "account_activity_duplicate_order"},
            )
        seen_order_ids.add(normalized_id)
        recent_order_times.append(datetime.fromtimestamp(order_time / 1000, tz=UTC))

    orders_today = coverage.get("orders_today")
    if (
        isinstance(orders_today, bool)
        or not isinstance(orders_today, int)
        or orders_today != len(seen_order_ids)
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "account_activity_order_count_mismatch"},
        )

    daily_loss = _stored_decimal(coverage.get("daily_loss"), "daily_loss", allow_zero=True)
    baseline_equity = _stored_decimal(baseline.total_equity, "baseline_equity")
    total_equity = _stored_decimal(risk_payload.get("total_equity"), "total_equity")
    expected_daily_loss = max(Decimal("0"), baseline_equity - total_equity)
    if daily_loss != expected_daily_loss:
        raise HTTPException(
            status_code=409,
            detail={"code": "account_activity_daily_loss_mismatch"},
        )

    risk_assets = risk_payload.get("assets")
    if not isinstance(risk_assets, list):
        raise HTTPException(status_code=409, detail={"code": "account_asset_valuation_missing"})
    assets: list[SpotAssetValuation] = []
    seen_assets: set[str] = set()
    target_asset: SpotAssetValuation | None = None
    for row in risk_assets:
        if not isinstance(row, dict):
            raise HTTPException(status_code=409, detail={"code": "account_asset_valuation_invalid"})
        asset = row.get("asset")
        if not isinstance(asset, str) or asset in seen_assets:
            raise HTTPException(status_code=409, detail={"code": "account_asset_valuation_invalid"})
        seen_assets.add(asset)
        value = SpotAssetValuation(
            asset=asset,
            available_quantity=_stored_decimal(row.get("available_quantity"), f"{asset}.available", allow_zero=True),
            locked_quantity=_stored_decimal(row.get("locked_quantity"), f"{asset}.locked", allow_zero=True),
            unit_price=_stored_decimal(row.get("unit_price"), f"{asset}.unit_price"),
            available_value=_stored_decimal(row.get("available_value"), f"{asset}.available_value", allow_zero=True),
            total_value=_stored_decimal(row.get("total_value"), f"{asset}.total_value", allow_zero=True),
        )
        if asset == "BTC":
            target_asset = value
        assets.append(value)
    _require_initial_session_asset_scope(
        [
            {
                "asset": asset.asset,
                "available_quantity": format(asset.available_quantity, "f"),
                "locked_quantity": format(asset.locked_quantity, "f"),
            }
            for asset in assets
        ],
        field_name="valued account assets",
    )

    quote_balance = next((asset for asset in assets if asset.asset == "USDT"), None)
    available_quote = _stored_decimal(
        risk_payload.get("available_quote_balance"),
        "available_quote_balance",
        allow_zero=True,
    )
    if quote_balance is None and available_quote != 0:
        raise HTTPException(status_code=409, detail={"code": "account_quote_balance_mismatch"})
    if quote_balance is not None and quote_balance.available_quantity != available_quote:
        raise HTTPException(status_code=409, detail={"code": "account_quote_balance_mismatch"})

    current_price = _stored_decimal(risk_payload.get("anchor_price"), "anchor_price")
    prices = risk_payload.get("prices")
    if not isinstance(prices, dict) or prices.get("BTCUSDT") != format(current_price, "f"):
        raise HTTPException(status_code=409, detail={"code": "account_anchor_price_mismatch"})
    valuation = BinanceSpotAccountValuation(
        account_connection_id=str(connection_id),
        account_credential_fingerprint=connection.credential_fingerprint,
        instrument_id="BTC/USDT",
        quote_currency="USDT",
        captured_at=_stored_utc(risk_payload.get("valuation_checked_at"), "valuation_checked_at"),
        market_data_at=_stored_utc(risk_payload.get("market_data_at"), "market_data_at"),
        current_price=current_price,
        total_equity=total_equity,
        available_quote_balance=available_quote,
        current_position_quantity=(
            target_asset.available_quantity + target_asset.locked_quantity
            if target_asset is not None else Decimal("0")
        ),
        available_position_quantity=(
            target_asset.available_quantity if target_asset is not None else Decimal("0")
        ),
        current_position_notional=(
            (target_asset.available_quantity + target_asset.locked_quantity) * current_price
            if target_asset is not None else Decimal("0")
        ),
        available_position_notional=(
            target_asset.available_quantity * current_price
            if target_asset is not None else Decimal("0")
        ),
        current_gross_exposure=_stored_decimal(
            risk_payload.get("gross_exposure"), "gross_exposure", allow_zero=True
        ),
        assets=tuple(assets),
    )
    valuation_age = (checked_at.astimezone(UTC) - valuation.captured_at).total_seconds()
    account_observed_at = _stored_utc(
        risk_payload.get("account_observed_at"),
        "account_observed_at",
    )
    if (
        valuation_age < 0
        or valuation_age > 60
        or account_observed_at != captured_at
        or abs((valuation.captured_at - account_observed_at).total_seconds()) > 60
        or valuation.market_data_at > valuation.captured_at
        or (valuation.captured_at - valuation.market_data_at).total_seconds() > 60
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "account_valuation_stale_or_noncontemporaneous"},
        )

    peak_equity = _stored_decimal(session_record.peak_equity, "peak_equity")
    updated_peak = max(peak_equity, baseline_equity, total_equity)
    if updated_peak != peak_equity:
        session_record.peak_equity = format(updated_peak, "f")
        db.commit()

    halt = db.get(StoredExecutionHalt, workspace_id)
    risk_context = build_binance_testnet_risk_context(
        valuation,
        session_start_equity=baseline_equity,
        peak_equity=updated_peak,
        recent_order_times=tuple(sorted(recent_order_times)),
        manual_halt=bool(halt.halted) if halt is not None else False,
        manual_halt_reason=halt.reason if halt is not None and halt.halted else None,
        snapshot_id=str(snapshot.id),
    )
    return risk_context, session_record, connection, snapshot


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

        session_ready = not blockers
        session_payload = _session_payload(session_record)
        session_payload["execution_ready"] = session_ready
        session_payload["readiness_blockers"] = [item["code"] for item in blockers]
        session_results.append({
            "session": session_payload,
            "connection_status": connection.status if connection is not None else "missing",
            "daily_baseline": baseline_payload,
            "latest_account_snapshot": snapshot_payload,
            "activity_coverage": activity_payload,
            "execution_ready": session_ready,
            "order_submission_enabled": session_ready,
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
    workspace_ready = (
        bool(session_results)
        and not workspace_blockers
        and not halted
        and all(item["execution_ready"] is True for item in session_results)
    )
    return {
        "workspace_id": str(workspace_id),
        "checked_at": checked_at.isoformat(),
        "halted": halted,
        "execution_ready": workspace_ready,
        "order_submission_enabled": workspace_ready,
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


@router.post("/orders/proposals", status_code=status.HTTP_201_CREATED)
def create_execution_proposal(
    workspace_id: UUID,
    body: ExecutionProposalRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Create a BTC/USDT Spot Testnet proposal using host-derived risk evidence."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    selected_session = db.scalar(
        select(StoredExecutionSession).where(
            StoredExecutionSession.id == body.session_id,
            StoredExecutionSession.workspace_id == workspace_id,
        )
    )
    if selected_session is None or selected_session.status != "active":
        raise HTTPException(status_code=409, detail={"code": "active_execution_session_required"})

    checked_at = datetime.now(UTC)
    risk_context, session_record, connection, snapshot = _load_trusted_execution_context(
        db,
        workspace_id=workspace_id,
        connection_id=selected_session.connection_id,
        checked_at=checked_at,
    )
    if session_record.id != selected_session.id:
        raise HTTPException(status_code=409, detail={"code": "execution_session_changed"})
    if body.side is Side.SELL and not (
        body.ownership_confirmed and body.possession_confirmed
    ):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "sell_ownership_and_possession_confirmation_required",
                "message": "A sell requires explicit confirmation that the BTC is owned and in possession.",
            },
        )

    try:
        quantity = Decimal(body.quantity)
        limit_price = Decimal(body.limit_price) if body.limit_price is not None else None
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(status_code=422, detail={"code": "invalid_order_amount"}) from None
    if not quantity.is_finite() or quantity <= 0:
        raise HTTPException(status_code=422, detail={"code": "invalid_order_quantity"})
    risk_payload = snapshot.payload.get("risk_valuation")
    if not isinstance(risk_payload, dict):
        raise HTTPException(status_code=409, detail={"code": "account_valuation_unavailable"})
    market_price = _stored_decimal(risk_payload.get("anchor_price"), "anchor_price")
    reference_price = limit_price if limit_price is not None else market_price

    intent = OrderIntent(
        intent_id=uuid4().hex,
        proposal=TradeProposal(
            instrument_id="BTC/USDT",
            asset_class=AssetClass.CRYPTO,
            side=body.side,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
            borrowed_funds=False,
            leverage=False,
            interest_or_swap_charge=False,
            short_selling=False,
            ownership_confirmed=body.ownership_confirmed,
            possession_confirmed=body.possession_confirmed,
            same_session_settlement=True,
            fx_sarf_review_confirmed=False,
        ),
        quantity=quantity,
        quote_currency="USDT",
        strategy_id="manual-user",
        strategy_version="0.1.0",
        proposed_at=risk_context.now,
        reference_price=reference_price,
    )
    try:
        execution_request = ExecutionRequest(
            intent=intent,
            order_type=body.order_type,
            limit_price=limit_price,
            time_in_force=body.time_in_force,
        )
        decision = evaluate_pretrade(
            intent,
            None,
            RiskEngine(),
            risk_context,
            decision_id=f"pretrade-{uuid4().hex}",
            account_evidence_snapshot_id=str(snapshot.id),
            account_evidence_snapshot_hash=snapshot.content_hash,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "execution_proposal_invalid", "message": str(exc)},
        ) from exc

    service = _execution_service(request)
    try:
        record = service.propose(
            execution_request,
            decision,
            workspace_id=str(workspace_id),
            account_connection_id=str(connection.id),
            account_credential_fingerprint=connection.credential_fingerprint,
            now=checked_at,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_proposal_rejected", "message": str(exc)},
        ) from exc
    db.commit()
    return {
        "order": _record_payload(record),
        "pretrade": decision.to_payload(),
        "account_connection_id": str(connection.id),
        "account_evidence_snapshot_id": str(snapshot.id),
        "account_evidence_snapshot_hash": snapshot.content_hash,
        "requires_human_approval": True,
        "order_submitted": False,
    }


def _load_persisted_order_and_revalidate(
    db: Session,
    *,
    request: Request,
    workspace_id: UUID,
    order_id: str,
) -> tuple[
    ExecutionService,
    object,
    ExecutionRequest,
    PreTradeDecision,
    RiskContext,
    StoredExchangeConnection,
    StoredExchangeAccountSnapshot,
]:
    """Load server-persisted order terms and recompute gates against current evidence."""
    service = _execution_service(request)
    try:
        record = service.repository.get(order_id, workspace_id=str(workspace_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="Execution order not found") from None
    if not record.account_connection_id or not record.account_credential_fingerprint:
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_order_account_binding_missing"},
        )
    try:
        stored_request = json.loads(record.request_json)
        stored_pretrade = json.loads(record.pretrade_json)
        execution_request = ExecutionRequest.from_payload(stored_request)
        decision = PreTradeDecision.from_payload(stored_pretrade)
        connection_id = UUID(record.account_connection_id)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "persisted_execution_order_invalid", "message": str(exc)},
        ) from exc
    risk_context, session_record, connection, snapshot = _load_trusted_execution_context(
        db,
        workspace_id=workspace_id,
        connection_id=connection_id,
        checked_at=datetime.now(UTC),
    )
    if (
        session_record.connection_id != connection_id
        or connection.credential_fingerprint != record.account_credential_fingerprint
        or decision.account_evidence_snapshot_id != str(snapshot.id)
        or decision.account_evidence_snapshot_hash != snapshot.content_hash
        or record.account_connection_id != str(connection.id)
        or record.account_credential_fingerprint != connection.credential_fingerprint
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "execution_evidence_changed",
                "message": "The account, credentials or evidence snapshot changed after the proposal. Create a new proposal.",
            },
        )
    if not decision.allowed:
        raise HTTPException(status_code=409, detail={"code": "pretrade_gate_rejected"})
    refreshed_decision = evaluate_pretrade(
        execution_request.intent,
        decision.review,
        RiskEngine(),
        risk_context,
        decision_id=decision.decision_id,
        account_evidence_snapshot_id=str(snapshot.id),
        account_evidence_snapshot_hash=snapshot.content_hash,
    )
    if refreshed_decision.to_payload() != decision.to_payload():
        raise HTTPException(
            status_code=409,
            detail={
                "code": "pretrade_decision_changed",
                "message": "The server-side risk or policy result changed. Create and review a new proposal.",
            },
        )
    return service, record, execution_request, decision, risk_context, connection, snapshot


@router.post("/orders/{order_id}/approve")
def approve_execution_order(
    workspace_id: UUID,
    order_id: str,
    body: ExecutionApprovalRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Record a human approval bound to the exact order, evidence and exchange credentials."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service, record, _execution_request, _decision, _context, connection, snapshot = (
        _load_persisted_order_and_revalidate(
            db,
            request=request,
            workspace_id=workspace_id,
            order_id=order_id,
        )
    )
    try:
        approved = service.approve(
            order_id,
            workspace_id=str(workspace_id),
            fingerprint=record.fingerprint,
            actor_id=str(principal.user_id),
            actor_type="human",
            account_connection_id=str(connection.id),
            account_credential_fingerprint=connection.credential_fingerprint,
            now=datetime.now(UTC),
        )
    except ExecutionApprovalError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_approval_rejected", "message": str(exc)},
        ) from exc
    db.commit()
    return {
        "order": _record_payload(approved),
        "approval_confirmation": body.approval_confirmation,
        "account_evidence_snapshot_id": str(snapshot.id),
        "order_submitted": False,
    }


@router.post("/orders/{order_id}/submit")
def submit_execution_order(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Submit a human-approved proposal once through an account-bound Testnet adapter."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service, record, execution_request, decision, _context, connection, snapshot = (
        _load_persisted_order_and_revalidate(
            db,
            request=request,
            workspace_id=workspace_id,
            order_id=order_id,
        )
    )
    if record.state.value != "approved":
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_order_not_approved"},
        )
    try:
        adapter = build_binance_testnet_adapter(
            db,
            settings=request.app.state.settings,
            workspace_id=workspace_id,
            connection_id=connection.id,
        )
        submitted = service.submit(
            order_id,
            execution_request,
            decision,
            adapter,
            workspace_id=str(workspace_id),
            now=datetime.now(UTC),
        )
    except ExecutionSubmissionUnknown as exc:
        current = service.repository.get(order_id, workspace_id=str(workspace_id))
        return {
            "order": _record_payload(current),
            "outcome": "unknown",
            "message": "Submission outcome is uncertain. Reconcile this same order; do not create a replacement.",
            "account_evidence_snapshot_id": str(snapshot.id),
        }
    except ExecutionFillReconciliationIncomplete as exc:
        current = service.repository.get(order_id, workspace_id=str(workspace_id))
        return {
            "order": _record_payload(current),
            "outcome": "fill_reconciliation_incomplete",
            "message": str(exc),
            "account_evidence_snapshot_id": str(snapshot.id),
        }
    except ExecutionHalted as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "workspace_execution_halted", "message": str(exc)},
        ) from exc
    except (ExecutionApprovalError, HTTPException) as exc:
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_submission_rejected", "message": str(exc)},
        ) from exc
    db.commit()
    return {
        "order": _record_payload(submitted),
        "outcome": "submitted",
        "account_evidence_snapshot_id": str(snapshot.id),
    }


@router.post("/orders/{order_id}/reconcile")
def reconcile_execution_order(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Refresh a submitted/unknown order by its stable client ID; never resubmits."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _execution_service(request)
    try:
        record = service.repository.get(order_id, workspace_id=str(workspace_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="Execution order not found") from None
    if not record.account_connection_id or not record.account_credential_fingerprint:
        raise HTTPException(status_code=409, detail={"code": "execution_order_account_binding_missing"})
    connection = db.scalar(
        select(StoredExchangeConnection).where(
            StoredExchangeConnection.id == UUID(record.account_connection_id),
            StoredExchangeConnection.workspace_id == workspace_id,
        )
    )
    if (
        connection is None
        or connection.status != "connected"
        or connection.revoked_at is not None
        or connection.credential_fingerprint != record.account_credential_fingerprint
    ):
        raise HTTPException(status_code=409, detail={"code": "execution_account_inactive_or_changed"})
    adapter = build_binance_testnet_adapter(
        db,
        settings=request.app.state.settings,
        workspace_id=workspace_id,
        connection_id=connection.id,
    )
    try:
        updated = service.reconcile(order_id, adapter, workspace_id=str(workspace_id))
    except ExecutionFillReconciliationIncomplete as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "fill_reconciliation_incomplete", "message": str(exc)},
        ) from exc
    except ExecutionSubmissionUnknown as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "execution_reconciliation_unknown", "message": str(exc)},
        ) from exc
    db.commit()
    return {"order": _record_payload(updated)}


@router.post("/orders/{order_id}/cancel")
def cancel_execution_order(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Cancel the unfilled remainder of one human-approved Testnet order."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _execution_service(request)
    try:
        record = service.repository.get(order_id, workspace_id=str(workspace_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="Execution order not found") from None
    if not record.account_connection_id or not record.account_credential_fingerprint:
        raise HTTPException(status_code=409, detail={"code": "execution_order_account_binding_missing"})
    connection = db.scalar(
        select(StoredExchangeConnection).where(
            StoredExchangeConnection.id == UUID(record.account_connection_id),
            StoredExchangeConnection.workspace_id == workspace_id,
        )
    )
    if (
        connection is None
        or connection.status != "connected"
        or connection.revoked_at is not None
        or connection.credential_fingerprint != record.account_credential_fingerprint
    ):
        raise HTTPException(status_code=409, detail={"code": "execution_account_inactive_or_changed"})
    adapter = build_binance_testnet_adapter(
        db,
        settings=request.app.state.settings,
        workspace_id=workspace_id,
        connection_id=connection.id,
    )
    try:
        updated = service.cancel(
            order_id,
            adapter,
            workspace_id=str(workspace_id),
            actor_id=str(principal.user_id),
            actor_type="human",
        )
    except ExecutionApprovalError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_cancel_rejected", "message": str(exc)},
        ) from exc
    except ExecutionFillReconciliationIncomplete as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "fill_reconciliation_incomplete", "message": str(exc)},
        ) from exc
    db.commit()
    return {"order": _record_payload(updated)}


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
