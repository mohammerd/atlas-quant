"""Authenticated, server-gated Binance Spot Testnet order lifecycle.

The browser supplies order intent and an explicit human confirmation only.
Account balances, marks, portfolio, activity reconciliation, risk decisions and
broker adapters are constructed by the trusted API host. This first route is
deliberately limited to an active Binance Spot Testnet session.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas_quant.api.auth import AuthenticatedPrincipal, require_authenticated_principal
from atlas_quant.api.database import get_session
from atlas_quant.api.execution import (
    _execution_service,
    _record_payload,
    _require_admin,
    _session_snapshot_hash,
    _INITIAL_ALLOWED_INSTRUMENTS,
)
from atlas_quant.api.execution_adapters import build_binance_testnet_adapter
from atlas_quant.api.execution_risk import (
    SpotValuationError,
    build_binance_spot_account_valuation,
    build_binance_testnet_risk_context,
    required_binance_spot_symbols,
)
from atlas_quant.api.exchange_connections import (
    _clients_for,
    _decrypt_connection,
    _encryption_key,
    _read_account_snapshot,
    _spot_symbol_universe_from_snapshot,
    _verify_exchange_permissions,
)
from atlas_quant.api.models import (
    StoredExchangeAccountSnapshot,
    StoredExchangeConnection,
    StoredExecutionHalt,
    StoredExecutionSession,
)
from atlas_quant.api.settings import Settings
from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.execution.binance_readonly import BinanceReadOnlyError, BinanceSpotClient
from atlas_quant.execution.contracts import (
    ExecutionRequest,
    ExecutionState,
    OrderType,
)
from atlas_quant.execution.service import (
    ExecutionApprovalError,
    ExecutionFillReconciliationIncomplete,
    ExecutionService,
    ExecutionStateError,
    ExecutionSubmissionUnknown,
)
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import OrderIntent
from atlas_quant.paper.pretrade import evaluate_pretrade
from atlas_quant.paper.risk import RiskConfig, RiskEngine

router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}/execution",
    tags=["execution-orders"],
)

_ACTIVE_STATES = {
    ExecutionState.AWAITING_APPROVAL,
    ExecutionState.APPROVED,
    ExecutionState.SUBMITTING,
    ExecutionState.UNKNOWN,
    ExecutionState.SUBMITTED,
    ExecutionState.PARTIALLY_FILLED,
}
_TERMINAL_STATES_WITHOUT_ACTIVITY = {
    ExecutionState.BLOCKED,
    ExecutionState.REJECTED,
}
_ORDER_RISK_CONFIG = RiskConfig(
    max_order_notional_base=Decimal("1000"),
    max_instrument_allocation_ratio=Decimal("0.20"),
    max_gross_exposure_ratio=Decimal("1.00"),
    max_daily_loss_ratio=Decimal("0.02"),
    max_drawdown_ratio=Decimal("0.10"),
    max_market_data_age_seconds=60,
    max_orders_per_hour=8,
    cooldown_seconds=30,
    version="atlas-testnet-live-v1",
)


class TestnetOrderSubmitRequest(BaseModel):
    """Order intent only. No account snapshot, risk decision or broker details."""

    model_config = ConfigDict(extra="forbid")

    connection_id: UUID
    intent_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
    instrument_id: str = Field(min_length=7, max_length=32, pattern=r"^[A-Z0-9]{2,20}/USDT$")
    side: Literal["buy", "sell"]
    quantity: Decimal = Field(gt=0)
    order_type: Literal["market", "limit"] = "market"
    limit_price: Decimal | None = Field(default=None, gt=0)
    time_in_force: Literal["GTC", "IOC", "FOK"] = "GTC"
    ownership_confirmed: bool = False
    possession_confirmed: bool = False
    confirm_testnet_order: bool = False

    @field_validator("intent_id", "instrument_id")
    @classmethod
    def normalize_identifiers(cls, value: str) -> str:
        return value.strip().upper() if "/" in value else value.strip()

    @field_validator("quantity", "limit_price")
    @classmethod
    def require_finite_decimals(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if not value.is_finite() or value <= 0:
            raise ValueError("order quantities and prices must be finite positive decimals")
        return value

    @model_validator(mode="after")
    def validate_order_type_price(self):
        if self.order_type == "limit" and self.limit_price is None:
            raise ValueError("limit orders require limit_price")
        if self.order_type == "market" and self.limit_price is not None:
            raise ValueError("market orders cannot include limit_price")
        return self


class HumanOrderConfirmation(BaseModel):
    """A direct human confirmation for reconciling/cancelling one order."""

    model_config = ConfigDict(extra="forbid")

    confirm: bool = False
    reason: str = Field(default="Operator requested order cancellation", min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason must not be blank")
        return value


def _now() -> datetime:
    return datetime.now(UTC)


def _decimal(value: object, field: str) -> Decimal:
    if value is None or isinstance(value, (bool, float)):
        raise HTTPException(
            status_code=409,
            detail={"code": "account_evidence_invalid", "message": f"{field} is not an exact decimal value."},
        )
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(
            status_code=409,
            detail={"code": "account_evidence_invalid", "message": f"{field} is malformed."},
        ) from None
    if not result.is_finite():
        raise HTTPException(
            status_code=409,
            detail={"code": "account_evidence_invalid", "message": f"{field} is not finite."},
        )
    return result


def _asset_totals_from_snapshot(payload: dict[str, object]) -> dict[str, Decimal]:
    rows = payload.get("assets")
    if not isinstance(rows, list) or not rows:
        raise HTTPException(
            status_code=409,
            detail={"code": "session_baseline_assets_missing"},
        )
    totals: dict[str, Decimal] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise HTTPException(status_code=409, detail={"code": "session_baseline_assets_invalid"})
        asset = row.get("asset")
        if not isinstance(asset, str) or not asset.isalnum() or asset != asset.upper() or asset in totals:
            raise HTTPException(status_code=409, detail={"code": "session_baseline_assets_invalid"})
        total_raw = row.get("total")
        if total_raw is None:
            available = row.get("available", row.get("available_quantity"))
            locked = row.get("locked", row.get("locked_quantity"))
            if available is None or locked is None:
                raise HTTPException(status_code=409, detail={"code": "session_baseline_assets_invalid"})
            total_raw = _decimal(available, f"baseline[{index}].available") + _decimal(
                locked, f"baseline[{index}].locked"
            )
        total = _decimal(total_raw, f"baseline[{index}].total")
        if total < 0:
            raise HTTPException(status_code=409, detail={"code": "session_baseline_assets_invalid"})
        totals[asset] = total
    return totals


def _current_asset_totals(account: dict[str, object]) -> dict[str, Decimal]:
    if account.get("accountType") != "SPOT" or account.get("canTrade") is not True:
        raise HTTPException(
            status_code=409,
            detail={"code": "testnet_spot_account_not_tradeable"},
        )
    rows = account.get("balances")
    if not isinstance(rows, list):
        raise HTTPException(status_code=409, detail={"code": "account_balance_evidence_missing"})
    totals: dict[str, Decimal] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise HTTPException(status_code=409, detail={"code": "account_balance_evidence_invalid"})
        asset = row.get("asset")
        if not isinstance(asset, str) or not asset.isalnum() or asset != asset.upper() or asset in totals:
            raise HTTPException(status_code=409, detail={"code": "account_balance_evidence_invalid"})
        free = _decimal(row.get("free"), f"balance[{index}].free")
        locked = _decimal(row.get("locked"), f"balance[{index}].locked")
        if free < 0 or locked < 0:
            raise HTTPException(status_code=409, detail={"code": "account_balance_evidence_invalid"})
        total = free + locked
        if total:
            totals[asset] = total
    return totals


def _reconcile_session_ledger(
    *,
    baseline_payload: dict[str, object],
    current_account: dict[str, object],
    session: StoredExecutionSession,
    connection_id: UUID,
    service: ExecutionService,
    workspace_id: UUID,
    now: datetime,
) -> tuple[list[object], tuple[datetime, ...]]:
    """Reconstruct balances from the opening account and persisted Atlas fills."""
    expected = _asset_totals_from_snapshot(baseline_payload)
    records = service.repository.list_orders(workspace_id=str(workspace_id), limit=500)
    if len(records) >= 500:
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_history_limit_reached", "message": "Atlas session history exceeded the reconciliation limit."},
        )

    recent_order_times: list[datetime] = []
    session_started_at = _as_utc(session.started_at)
    for record in records:
        created_at = _as_utc(record.created_at)
        if created_at < session_started_at:
            continue
        if record.account_connection_id != str(connection_id):
            if record.account_connection_id is None and record.state not in _TERMINAL_STATES_WITHOUT_ACTIVITY:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "unbound_execution_history", "message": "An execution in this session is not bound to the active exchange account."},
                )
            continue

        if record.state in _ACTIVE_STATES:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "another_execution_order_unresolved",
                    "message": "Resolve the existing Atlas order before submitting another order.",
                },
            )
        if record.state not in _TERMINAL_STATES_WITHOUT_ACTIVITY and created_at >= now - timedelta(hours=1):
            recent_order_times.append(created_at)

        fills = service.repository.list_fills(record.order_id, workspace_id=str(workspace_id))
        if record.state is ExecutionState.FILLED and not fills:
            raise HTTPException(
                status_code=409,
                detail={"code": "execution_fill_ledger_incomplete", "message": "A filled Atlas order has no persisted fill evidence."},
            )
        for fill in fills:
            if (
                fill.client_order_id != record.client_order_id
                or fill.executed_at < session_started_at
                or fill.executed_at > now
            ):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "execution_fill_identity_mismatch"},
                )
            base_asset, quote_asset = fill.instrument_id.split("/", 1)
            notional = fill.quantity * fill.price
            expected[base_asset] = expected.get(base_asset, Decimal(0)) + (
                fill.quantity if fill.side is Side.BUY else -fill.quantity
            )
            expected[quote_asset] = expected.get(quote_asset, Decimal(0)) + (
                -notional if fill.side is Side.BUY else notional
            )
            for fee in fill.fees:
                expected[fee.currency] = expected.get(fee.currency, Decimal(0)) - fee.amount

    observed = _current_asset_totals(current_account)
    differences = {
        asset: {
            "expected": str(expected.get(asset, Decimal(0))),
            "observed": str(observed.get(asset, Decimal(0))),
        }
        for asset in sorted(set(expected) | set(observed))
        if expected.get(asset, Decimal(0)) != observed.get(asset, Decimal(0))
    }
    if differences:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "session_balance_reconciliation_failed",
                "message": "The signed exchange balances do not match the session opening balances plus Atlas's persisted fills. Manual trades, transfers or incomplete fill history are not permitted during an active session.",
                "differences": differences,
            },
        )
    return records, tuple(sorted(recent_order_times))


def _active_session(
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
            detail={"code": "active_execution_session_required", "message": "Open a dedicated Binance Spot Testnet session first."},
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
        or session.exchange != "binance_spot"
        or session.environment != "testnet"
        or connection.credential_fingerprint != session.credential_fingerprint
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_account_mismatch"},
        )
    opening = db.get(StoredExchangeAccountSnapshot, session.baseline_snapshot_id)
    if (
        opening is None
        or opening.workspace_id != workspace_id
        or opening.connection_id != connection_id
        or opening.exchange != "binance_spot"
        or opening.content_hash != session.baseline_snapshot_hash
        or opening.content_hash != _session_snapshot_hash(
            workspace_id,
            connection_id,
            "binance_spot",
            _as_utc(opening.captured_at),
            opening.payload,
        )
        or opening.payload.get("capture_kind") != "execution_session_baseline"
        or not isinstance(opening.payload.get("risk_valuation"), dict)
        or opening.payload["risk_valuation"].get("status") != "available"
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "execution_session_baseline_integrity_failed"},
        )
    return session, connection, opening


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _current_testnet_evidence(
    *,
    db: Session,
    request: Request,
    workspace_id: UUID,
    connection: StoredExchangeConnection,
    session: StoredExecutionSession,
    opening: StoredExchangeAccountSnapshot,
    instrument_id: str,
    service: ExecutionService,
) -> tuple[object, object, tuple[datetime, ...], datetime]:
    settings: Settings = request.app.state.settings
    key = _encryption_key(settings)
    credentials = _decrypt_connection(connection, key=key)
    if credentials.get("api_environment", "production") != "testnet":
        raise HTTPException(status_code=409, detail={"code": "production_execution_disabled"})
    clients = _clients_for(connection.exchange, credentials)
    if not isinstance(clients.account, BinanceSpotClient):
        raise HTTPException(status_code=409, detail={"code": "unsupported_execution_provider"})
    client = clients.account
    try:
        client.sync_server_time()
        _verify_exchange_permissions(connection.exchange, clients)
        snapshot = _read_account_snapshot(
            connection.exchange,
            clients,
            include_raw_binance_account=True,
        )
        raw_account = snapshot.pop("_raw_account", None)
        account_observed_at = snapshot.pop("_account_observed_at", None)
        if not isinstance(raw_account, dict) or not isinstance(account_observed_at, datetime):
            raise HTTPException(status_code=503, detail={"code": "signed_account_snapshot_unavailable"})
        if snapshot.get("open_orders"):
            raise HTTPException(
                status_code=409,
                detail={"code": "open_orders_must_be_reconciled", "message": "The exchange account still has open orders."},
            )
        symbol_universe = _spot_symbol_universe_from_snapshot(snapshot)
        target_symbol = instrument_id.replace("/", "")
        if target_symbol not in symbol_universe:
            raise HTTPException(status_code=409, detail={"code": "instrument_not_spot_enabled"})
        symbols = required_binance_spot_symbols(
            raw_account,
            instrument_id=instrument_id,
            quote_currency="USDT",
        )
        price_snapshot = client.fetch_spot_price_snapshot(symbols)
    except HTTPException:
        raise
    except BinanceReadOnlyError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "exchange_evidence_unavailable", "message": str(exc)},
        ) from exc
    except (TypeError, ValueError, SpotValuationError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "exchange_evidence_rejected", "message": str(exc)},
        ) from exc

    checked_at = _now()
    if abs((_as_utc(account_observed_at) - _as_utc(price_snapshot.retrieved_at)).total_seconds()) > 60:
        raise HTTPException(
            status_code=409,
            detail={"code": "market_and_account_observation_not_contemporaneous"},
        )

    try:
        valuation = build_binance_spot_account_valuation(
            raw_account,
            price_snapshot,
            instrument_id=instrument_id,
            quote_currency="USDT",
            account_connection_id=str(connection.id),
            account_credential_fingerprint=connection.credential_fingerprint,
            now=checked_at,
            max_market_data_age_seconds=60,
        )
    except (SpotValuationError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "account_risk_valuation_rejected", "message": str(exc)},
        ) from exc

    _records, recent_times = _reconcile_session_ledger(
        baseline_payload=opening.payload,
        current_account=raw_account,
        session=session,
        connection_id=connection.id,
        service=service,
        workspace_id=workspace_id,
        now=checked_at,
    )

    session_start_equity = _decimal(session.baseline_equity, "session baseline equity")
    peak_equity = max(_decimal(session.peak_equity, "session peak equity"), valuation.total_equity)
    if peak_equity != _decimal(session.peak_equity, "session peak equity"):
        session.peak_equity = format(peak_equity, "f")

    halt = db.get(StoredExecutionHalt, workspace_id)
    risk_context = build_binance_testnet_risk_context(
        valuation,
        session_start_equity=session_start_equity,
        peak_equity=peak_equity,
        recent_order_times=recent_times,
        manual_halt=bool(halt.halted) if halt is not None else False,
        manual_halt_reason=halt.reason if halt is not None and halt.halted else None,
    )

    valuation_payload = {
        "status": "available",
        "scope": "binance_spot_testnet_account_mark_to_market",
        "environment": "testnet",
        "account_connection_id": str(connection.id),
        "account_credential_fingerprint": connection.credential_fingerprint,
        "quote_currency": valuation.quote_currency,
        "instrument_id": valuation.instrument_id,
        "captured_at": checked_at.isoformat(),
        "market_data_at": valuation.market_data_at.isoformat(),
        "current_price": format(valuation.current_price, "f"),
        "total_equity": format(valuation.total_equity, "f"),
        "available_quote_balance": format(valuation.available_quote_balance, "f"),
        "gross_exposure": format(valuation.current_gross_exposure, "f"),
        "assets": [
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
        "session_ledger_reconciled": True,
        "session_peak_equity": format(peak_equity, "f"),
    }
    persisted_payload = {
        "environment": "testnet",
        "account_scope": "Binance Spot Testnet",
        "assets": snapshot.get("assets", []),
        "open_orders": [],
        "activity_read_available": True,
        "spot_symbol_universe": [
            {"symbol": symbol, "base_asset": pair[0], "quote_asset": pair[1]}
            for symbol, pair in sorted(symbol_universe.items())
        ],
        "spot_symbol_universe_status": "available",
        "risk_valuation": valuation_payload,
        "capture_kind": "execution_pretrade_snapshot",
        "session_id": str(session.id),
        "session_ledger_reconciled": True,
    }
    snapshot_hash = _session_snapshot_hash(
        workspace_id,
        connection.id,
        connection.exchange,
        checked_at,
        persisted_payload,
    )
    db.add(StoredExchangeAccountSnapshot(
        workspace_id=workspace_id,
        connection_id=connection.id,
        exchange=connection.exchange,
        captured_at=checked_at,
        payload=persisted_payload,
        content_hash=snapshot_hash,
    ))
    # Keep the execution-session row lock acquired by _active_session until
    # the caller persists its response. This serializes Testnet order attempts
    # for the dedicated account while reconciliation and submission run.
    db.flush()
    return valuation, risk_context, recent_times, checked_at


def _order_record_payload(record) -> dict[str, object]:
    return _record_payload(record)


def _service(request: Request) -> ExecutionService:
    return _execution_service(request)


@router.post("/orders/submit")
def submit_testnet_order(
    workspace_id: UUID,
    body: TestnetOrderSubmitRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Create, human-approve and submit one order to Binance Spot Testnet."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    if body.confirm_testnet_order is not True:
        raise HTTPException(
            status_code=422,
            detail={"code": "explicit_testnet_confirmation_required"},
        )
    if body.instrument_id.split("/", 1)[1] != "USDT":
        raise HTTPException(
            status_code=422,
            detail={"code": "unsupported_quote_currency", "message": "Initial live execution is restricted to USDT-quoted Spot pairs."},
        )
    if body.side == "sell" and not (
        body.ownership_confirmed is True and body.possession_confirmed is True
    ):
        raise HTTPException(
            status_code=422,
            detail={"code": "sell_ownership_and_possession_confirmation_required"},
        )

    now = _now()
    service = _service(request)
    session, connection, opening = _active_session(
        db,
        workspace_id=workspace_id,
        connection_id=body.connection_id,
    )
    allowed_instruments = opening.payload.get("allowed_instrument_ids")
    if (
        tuple(allowed_instruments or ()) != _INITIAL_ALLOWED_INSTRUMENTS
        or body.instrument_id not in _INITIAL_ALLOWED_INSTRUMENTS
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "session_instrument_scope_missing",
                "message": "This V0.1 Testnet session is restricted to its approved BTC/USDT instrument scope.",
            },
        )
    valuation, risk_context, _recent_times, now = _current_testnet_evidence(
        db=db,
        request=request,
        workspace_id=workspace_id,
        connection=connection,
        session=session,
        opening=opening,
        instrument_id=body.instrument_id,
        service=service,
    )

    reference_price = valuation.current_price
    if body.order_type == "limit":
        assert body.limit_price is not None
        # For a buy, assess notional at the higher price; for a sell, use the
        # current market reference while still enforcing the separate limit.
        reference_price = max(reference_price, body.limit_price) if body.side == "buy" else reference_price

    proposal = TradeProposal(
        instrument_id=body.instrument_id,
        asset_class=AssetClass.CRYPTO,
        side=Side(body.side),
        transaction_kind=TransactionKind.SPOT,
        cash_funded=True,
        ownership_confirmed=body.ownership_confirmed,
        possession_confirmed=body.possession_confirmed,
    )
    intent = OrderIntent(
        intent_id=body.intent_id,
        proposal=proposal,
        quantity=body.quantity,
        quote_currency="USDT",
        strategy_id="manual-atlas",
        strategy_version="testnet-v1",
        proposed_at=now,
        reference_price=reference_price,
    )
    order_request = ExecutionRequest(
        intent=intent,
        order_type=OrderType(body.order_type),
        limit_price=body.limit_price,
        time_in_force=body.time_in_force,
    )
    decision = evaluate_pretrade(
        intent,
        review=None,
        risk_engine=RiskEngine(_ORDER_RISK_CONFIG),
        risk_context=risk_context,
        decision_id=f"pretrade-{uuid4().hex}",
    )
    record = service.propose(
        order_request,
        decision,
        workspace_id=str(workspace_id),
        account_connection_id=str(connection.id),
        account_credential_fingerprint=connection.credential_fingerprint,
        now=now,
    )
    if record.state is ExecutionState.BLOCKED or not decision.allowed:
        db.commit()
        return {
            "order": _order_record_payload(record),
            "pretrade": decision.to_payload(),
            "submitted": False,
            "outcome": "blocked",
        }
    if record.state is not ExecutionState.AWAITING_APPROVAL:
        # An intent ID is idempotent. Never re-submit an earlier request just
        # because the client repeated its HTTP request after a timeout.
        db.commit()
        return {
            "order": _order_record_payload(record),
            "submitted": False,
            "outcome": "existing_order",
            "reconcile_required": record.state in {
                ExecutionState.SUBMITTING,
                ExecutionState.UNKNOWN,
                ExecutionState.SUBMITTED,
                ExecutionState.PARTIALLY_FILLED,
            },
        }

    try:
        approved = service.approve(
            record.order_id,
            workspace_id=str(workspace_id),
            fingerprint=record.fingerprint,
            actor_id=str(principal.user_id),
            actor_type="human",
            account_connection_id=str(connection.id),
            account_credential_fingerprint=connection.credential_fingerprint,
            now=now,
        )
        adapter = build_binance_testnet_adapter(
            db,
            settings=request.app.state.settings,
            workspace_id=workspace_id,
            connection_id=connection.id,
        )
        service.submit(
            approved.order_id,
            order_request,
            decision,
            adapter,
            workspace_id=str(workspace_id),
            now=_now(),
        )
    except (ExecutionFillReconciliationIncomplete, ExecutionSubmissionUnknown) as exc:
        current = service.repository.get(record.order_id, workspace_id=str(workspace_id))
        db.commit()
        return {
            "order": _order_record_payload(current),
            "submitted": current.state not in {ExecutionState.BLOCKED, ExecutionState.REJECTED},
            "outcome": "unknown_or_reconciliation_incomplete",
            "message": str(exc),
            "reconcile_required": True,
        }
    except (ExecutionApprovalError, ExecutionStateError) as exc:
        raise HTTPException(status_code=409, detail={"code": "execution_gate_rejected", "message": str(exc)}) from exc

    current = service.repository.get(record.order_id, workspace_id=str(workspace_id))
    db.commit()
    return {
        "order": _order_record_payload(current),
        "pretrade": decision.to_payload(),
        "submitted": True,
        "outcome": current.state.value,
        "reconcile_required": current.state in {
            ExecutionState.UNKNOWN,
            ExecutionState.SUBMITTED,
            ExecutionState.PARTIALLY_FILLED,
        },
    }


@router.post("/orders/{order_id}/reconcile")
def reconcile_testnet_order(
    workspace_id: UUID,
    order_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Reconcile a prior Testnet submission by its existing stable client order ID."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    service = _service(request)
    try:
        record = service.repository.get(order_id, workspace_id=str(workspace_id))
    except KeyError:
        raise HTTPException(status_code=404, detail={"code": "execution_order_not_found"}) from None
    if not record.account_connection_id or record.account_credential_fingerprint is None:
        raise HTTPException(status_code=409, detail={"code": "execution_order_account_binding_missing"})
    connection_id = UUID(record.account_connection_id)
    session, connection, _opening = _active_session(
        db,
        workspace_id=workspace_id,
        connection_id=connection_id,
    )
    if record.account_credential_fingerprint != session.credential_fingerprint:
        raise HTTPException(status_code=409, detail={"code": "execution_order_credential_mismatch"})
    adapter = build_binance_testnet_adapter(
        db,
        settings=request.app.state.settings,
        workspace_id=workspace_id,
        connection_id=connection.id,
    )
    try:
        updated = service.reconcile(
            order_id,
            adapter,
            workspace_id=str(workspace_id),
        )
    except ExecutionStateError as exc:
        raise HTTPException(status_code=409, detail={"code": "order_not_reconcilable", "message": str(exc)}) from exc
    return {"order": _order_record_payload(updated), "reconciled": True}


@router.post("/orders/{order_id}/cancel")
def cancel_testnet_order(
    workspace_id: UUID,
    order_id: str,
    body: HumanOrderConfirmation,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Cancel the unfilled remainder of a Testnet order after human confirmation."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    if body.confirm is not True:
        raise HTTPException(status_code=422, detail={"code": "explicit_cancel_confirmation_required"})
    service = _service(request)
    try:
        record = service.repository.get(order_id, workspace_id=str(workspace_id))
    except KeyError:
        raise HTTPException(status_code=404, detail={"code": "execution_order_not_found"}) from None
    if not record.account_connection_id or record.account_credential_fingerprint is None:
        raise HTTPException(status_code=409, detail={"code": "execution_order_account_binding_missing"})
    connection_id = UUID(record.account_connection_id)
    session, connection, _opening = _active_session(
        db,
        workspace_id=workspace_id,
        connection_id=connection_id,
    )
    if record.account_credential_fingerprint != session.credential_fingerprint:
        raise HTTPException(status_code=409, detail={"code": "execution_order_credential_mismatch"})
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
    except ExecutionStateError as exc:
        raise HTTPException(status_code=409, detail={"code": "order_not_cancellable", "message": str(exc)}) from exc
    return {
        "order": _order_record_payload(updated),
        "cancel_requested": True,
        "reason": body.reason,
    }
