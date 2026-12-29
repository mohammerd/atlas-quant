"""Fail-closed account-ledger reconciliation for dedicated Binance Spot sessions.

This module never contacts an exchange. It proves that the signed current Spot
balance vector is explained by the session opening balances plus every Atlas
order fill persisted by the trusted execution service. A session must be
explicitly dedicated to Atlas; unresolved orders, unverified fills, external
balance changes and missing session/day evidence block trading.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import BrokerFill, ExecutionState


_ASSET = re.compile(r"^[A-Z0-9]{2,12}$")
_INSTRUMENT = re.compile(r"^([A-Z0-9]{2,12})/([A-Z0-9]{2,12})$")

_TERMINAL_SUBMITTED_STATES = {
    ExecutionState.FILLED.value,
    ExecutionState.CANCELLED.value,
    ExecutionState.REJECTED.value,
}


class SessionActivityError(ValueError):
    """Session order/fill evidence is malformed or cannot be reconciled."""


@dataclass(frozen=True, slots=True)
class SessionBalanceDifference:
    """One native-asset balance that does not match the Atlas fill ledger."""

    asset: str
    expected: Decimal
    observed: Decimal


@dataclass(frozen=True, slots=True)
class SessionActivityReconciliation:
    """Evidence-backed daily activity and balance reconciliation result."""

    orders_today: int | None
    daily_loss: Decimal | None
    orders_reconciled: int
    fills_reconciled: int
    balance_differences: tuple[SessionBalanceDifference, ...]
    rejection_codes: tuple[str, ...]

    @property
    def complete(self) -> bool:
        """True only when order lifecycle, fills and asset balances all reconcile."""
        return not self.rejection_codes and not self.balance_differences


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SessionActivityError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _decimal(value: object, field: str, *, signed: bool = False) -> Decimal:
    if isinstance(value, bool) or value is None or isinstance(value, float):
        raise SessionActivityError(f"{field} must be an exact decimal string or Decimal")
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise SessionActivityError(f"{field} is not a valid decimal") from None
    if not parsed.is_finite() or (not signed and parsed < 0):
        qualifier = "finite" if signed else "finite and non-negative"
        raise SessionActivityError(f"{field} must be {qualifier}")
    return parsed


def _asset(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ASSET.fullmatch(value):
        raise SessionActivityError(f"{field} must be an uppercase asset code")
    return value


def asset_vector_from_snapshot(rows: Sequence[Mapping[str, object]]) -> dict[str, Decimal]:
    """Normalize persisted snapshot asset rows into exact total asset quantities."""
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise SessionActivityError("snapshot assets must be a sequence")
    result: dict[str, Decimal] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise SessionActivityError(f"snapshot assets[{index}] is malformed")
        asset = _asset(row.get("asset"), f"snapshot assets[{index}].asset")
        if asset in result:
            raise SessionActivityError(f"snapshot contains duplicate {asset} balances")
        if "total" in row:
            total = _decimal(row.get("total"), f"snapshot {asset}.total")
        else:
            available = row.get("available_quantity", row.get("available"))
            locked = row.get("locked_quantity", row.get("locked"))
            total = _decimal(available, f"snapshot {asset}.available") + _decimal(
                locked, f"snapshot {asset}.locked"
            )
        if total:
            result[asset] = total
    return result


def _current_account_vector(account: Mapping[str, object]) -> dict[str, Decimal]:
    if account.get("accountType") != "SPOT" or account.get("canTrade") is not True:
        raise SessionActivityError("a trade-enabled Binance Spot account is required")
    permissions = account.get("permissions")
    if permissions is not None and (
        not isinstance(permissions, list) or "SPOT" not in permissions
    ):
        raise SessionActivityError("Binance account permissions do not confirm Spot access")
    rows = account.get("balances")
    if not isinstance(rows, list):
        raise SessionActivityError("signed account response omitted balances")
    result: dict[str, Decimal] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise SessionActivityError(f"signed account balances[{index}] is malformed")
        asset = _asset(row.get("asset"), f"signed account balances[{index}].asset")
        if asset in result:
            raise SessionActivityError(f"signed account contains duplicate {asset} balances")
        total = _decimal(row.get("free"), f"signed account {asset}.free") + _decimal(
            row.get("locked"), f"signed account {asset}.locked"
        )
        if total:
            result[asset] = total
    return result


def compare_session_asset_balances(
    opening_assets: Sequence[Mapping[str, object]],
    current_account: Mapping[str, object],
) -> tuple[SessionBalanceDifference, ...]:
    """Compare two asset vectors without inferring missing activity."""
    opening = asset_vector_from_snapshot(opening_assets)
    current = _current_account_vector(current_account)
    return tuple(
        SessionBalanceDifference(
            asset=asset,
            expected=opening.get(asset, Decimal(0)),
            observed=current.get(asset, Decimal(0)),
        )
        for asset in sorted(set(opening) | set(current))
        if opening.get(asset, Decimal(0)) != current.get(asset, Decimal(0))
    )


def _order_payload(order: Mapping[str, object]) -> tuple[dict[str, object], dict[str, object]]:
    raw_request = order.get("request_json")
    raw_receipt = order.get("receipt_json")
    if not isinstance(raw_request, str):
        raise SessionActivityError("persisted order omitted its immutable request")
    try:
        request = json.loads(raw_request)
    except (TypeError, json.JSONDecodeError):
        raise SessionActivityError("persisted order request is malformed") from None
    if not isinstance(request, dict):
        raise SessionActivityError("persisted order request is malformed")
    if raw_receipt is None:
        raise SessionActivityError("submitted order omitted its provider receipt")
    if not isinstance(raw_receipt, str):
        raise SessionActivityError("persisted order receipt is malformed")
    try:
        receipt = json.loads(raw_receipt)
    except (TypeError, json.JSONDecodeError):
        raise SessionActivityError("persisted order receipt is malformed") from None
    if not isinstance(receipt, dict):
        raise SessionActivityError("persisted order receipt is malformed")
    return request, receipt


def reconcile_execution_session_activity(
    opening_assets: Sequence[Mapping[str, object]],
    current_account: Mapping[str, object],
    orders: Sequence[Mapping[str, object]],
    fills_by_order: Mapping[str, Sequence[BrokerFill]],
    *,
    account_connection_id: str,
    account_credential_fingerprint: str,
    session_started_at: datetime,
    utc_day_start: datetime,
    now: datetime,
    daily_baseline_equity: Decimal,
    current_equity: Decimal,
) -> SessionActivityReconciliation:
    """Reconcile a dedicated Spot session against its complete Atlas order ledger.

    The caller must verify the signed UTC-day baseline, session snapshot hash,
    account credential fingerprint, and explicit no-prior-activity acknowledgement.
    This function independently rejects unresolved Atlas orders, incomplete
    provider fills, unexpected fees/assets, or any external balance difference.
    """
    if not account_connection_id.strip():
        raise SessionActivityError("account_connection_id is required")
    if not re.fullmatch(r"[0-9a-f]{64}", account_credential_fingerprint):
        raise SessionActivityError("account credential fingerprint is invalid")
    started = _utc(session_started_at, "session_started_at")
    day_start = _utc(utc_day_start, "utc_day_start")
    checked = _utc(now, "now")
    if day_start > started or started > checked:
        raise SessionActivityError("session timestamps are inconsistent")
    baseline_equity = _decimal(daily_baseline_equity, "daily_baseline_equity")
    current_equity_value = _decimal(current_equity, "current_equity")
    if baseline_equity <= 0:
        raise SessionActivityError("daily baseline equity must be positive")
    if current_equity_value <= 0:
        raise SessionActivityError("current account equity must be positive")

    expected = asset_vector_from_snapshot(opening_assets)
    current = _current_account_vector(current_account)
    deltas: dict[str, Decimal] = {}
    rejections: list[str] = []
    orders_today = 0
    reconciled_orders = 0
    reconciled_fills = 0
    seen_fill_ids: set[tuple[str, str]] = set()

    for order_index, order in enumerate(orders):
        if not isinstance(order, Mapping):
            raise SessionActivityError(f"orders[{order_index}] is malformed")
        order_id = order.get("order_id")
        if not isinstance(order_id, str) or not order_id:
            raise SessionActivityError(f"orders[{order_index}] omitted order_id")
        created = _utc(order.get("created_at"), f"orders[{order_index}].created_at")
        if created > checked:
            rejections.append("ORDER_TIMESTAMP_IN_FUTURE")
            continue
        state = order.get("state")
        if isinstance(state, ExecutionState):
            state = state.value
        if not isinstance(state, str):
            raise SessionActivityError(f"order {order_id} has an invalid state")
        if state == ExecutionState.BLOCKED.value:
            if fills_by_order.get(order_id):
                rejections.append("BLOCKED_ORDER_HAS_PROVIDER_FILLS")
            continue
        if created < started:
            if created >= day_start:
                rejections.append("ORDER_EXISTS_BEFORE_SESSION_START_TODAY")
            continue
        if created >= day_start:
            orders_today += 1
        if (
            order.get("account_connection_id") != account_connection_id
            or order.get("account_credential_fingerprint") != account_credential_fingerprint
        ):
            rejections.append("ORDER_ACCOUNT_IDENTITY_MISMATCH")
            continue
        if state not in _TERMINAL_SUBMITTED_STATES:
            rejections.append("ORDER_LIFECYCLE_UNRESOLVED")
            continue

        request, receipt = _order_payload(order)
        if receipt.get("client_order_id") != order.get("client_order_id"):
            rejections.append("ORDER_RECEIPT_CLIENT_ID_MISMATCH")
            continue
        instrument = request.get("instrument_id")
        match = _INSTRUMENT.fullmatch(instrument) if isinstance(instrument, str) else None
        if match is None or match.group(1) == match.group(2):
            rejections.append("ORDER_INSTRUMENT_INVALID")
            continue
        base_asset, quote_asset = match.groups()
        try:
            side = Side(str(request.get("side")))
            requested_quantity = _decimal(request.get("quantity"), "order.quantity")
            executed_quantity = _decimal(receipt.get("executed_quantity"), "receipt.executed_quantity")
        except (ValueError, TypeError, SessionActivityError):
            rejections.append("ORDER_QUANTITY_OR_SIDE_INVALID")
            continue
        venue_order_id = receipt.get("venue_order_id")
        if venue_order_id != order.get("venue_order_id"):
            rejections.append("ORDER_RECEIPT_VENUE_ID_MISMATCH")
            continue
        order_fills = fills_by_order.get(order_id, ())
        fill_total = Decimal(0)
        local_fill_ids: set[str] = set()
        order_fill_valid = True
        for fill in order_fills:
            if not isinstance(fill, BrokerFill):
                raise SessionActivityError(f"order {order_id} contains a malformed persisted fill")
            identity = (fill.provider, fill.provider_fill_id)
            if identity in seen_fill_ids or fill.provider_fill_id in local_fill_ids:
                rejections.append("DUPLICATE_PROVIDER_FILL")
                order_fill_valid = False
                break
            seen_fill_ids.add(identity)
            local_fill_ids.add(fill.provider_fill_id)
            if (
                fill.provider != "binance_spot"
                or fill.client_order_id != order.get("client_order_id")
                or fill.venue_order_id != venue_order_id
                or fill.instrument_id != instrument
                or fill.side is not side
                or fill.quantity <= 0
                or fill.price <= 0
            ):
                rejections.append("PROVIDER_FILL_ORDER_MISMATCH")
                order_fill_valid = False
                break
            executed_at = _utc(fill.executed_at, "fill.executed_at")
            if executed_at < started or executed_at > checked:
                rejections.append("PROVIDER_FILL_OUTSIDE_SESSION")
                order_fill_valid = False
                break
            fill_total += fill.quantity
            base_delta = fill.quantity if side is Side.BUY else -fill.quantity
            quote_delta = -(fill.quantity * fill.price) if side is Side.BUY else fill.quantity * fill.price
            deltas[base_asset] = deltas.get(base_asset, Decimal(0)) + base_delta
            deltas[quote_asset] = deltas.get(quote_asset, Decimal(0)) + quote_delta
            for fee in fill.fees:
                fee_asset = _asset(fee.currency, "fill fee currency")
                fee_amount = _decimal(fee.amount, "fill fee amount", signed=True)
                deltas[fee_asset] = deltas.get(fee_asset, Decimal(0)) - fee_amount
            reconciled_fills += 1
        if not order_fill_valid:
            continue
        if fill_total != executed_quantity:
            rejections.append("PROVIDER_FILL_QUANTITY_MISMATCH")
            continue
        if executed_quantity > requested_quantity:
            rejections.append("PROVIDER_FILL_EXCEEDS_ORDER_QUANTITY")
            continue
        if executed_quantity > 0 and (not isinstance(venue_order_id, str) or not venue_order_id):
            rejections.append("EXECUTED_ORDER_MISSING_VENUE_ID")
            continue
        if executed_quantity == 0 and order_fills:
            rejections.append("UNFILLED_ORDER_HAS_PROVIDER_FILLS")
            continue
        reconciled_orders += 1

    for asset, delta in deltas.items():
        expected[asset] = expected.get(asset, Decimal(0)) + delta
    differences = tuple(
        SessionBalanceDifference(
            asset=asset,
            expected=expected.get(asset, Decimal(0)),
            observed=current.get(asset, Decimal(0)),
        )
        for asset in sorted(set(expected) | set(current))
        if expected.get(asset, Decimal(0)) != current.get(asset, Decimal(0))
    )
    if differences:
        rejections.append("ACCOUNT_BALANCE_RECONCILIATION_FAILED")
    if rejections:
        return SessionActivityReconciliation(
            orders_today=None,
            daily_loss=None,
            orders_reconciled=reconciled_orders,
            fills_reconciled=reconciled_fills,
            balance_differences=differences,
            rejection_codes=tuple(dict.fromkeys(rejections)),
        )

    daily_loss = max(
        Decimal(0),
        (baseline_equity - current_equity_value) / baseline_equity,
    )
    return SessionActivityReconciliation(
        orders_today=orders_today,
        daily_loss=daily_loss,
        orders_reconciled=reconciled_orders,
        fills_reconciled=reconciled_fills,
        balance_differences=(),
        rejection_codes=(),
    )
