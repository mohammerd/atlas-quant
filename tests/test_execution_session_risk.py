from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json

from atlas_quant.api.execution_session_risk import (
    reconcile_execution_session_activity,
)
from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import BrokerFee, BrokerFill, ExecutionState


NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
START = NOW - timedelta(hours=2)
DAY_START = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
CONNECTION_ID = "connection-1"
FINGERPRINT = "a" * 64


def _order(*, state="filled", executed="0.01", requested_quantity="0.01", instrument="BTC/USDT", side="buy", created_at=None):
    request = {
        "instrument_id": instrument,
        "side": side,
        "quantity": requested_quantity,
    }
    receipt = {
        "client_order_id": "aq-client-1",
        "venue_order_id": "12345",
        "executed_quantity": executed,
    }
    return {
        "order_id": "order-1",
        "client_order_id": "aq-client-1",
        "state": state,
        "created_at": created_at or START + timedelta(minutes=1),
        "account_connection_id": CONNECTION_ID,
        "account_credential_fingerprint": FINGERPRINT,
        "request_json": json.dumps(request),
        "receipt_json": json.dumps(receipt),
        "venue_order_id": "12345",
    }


def _fill(
    *,
    provider_fill_id="fill-1",
    instrument="BTC/USDT",
    side=Side.BUY,
    quantity="0.01",
    price="10000",
    fees=(BrokerFee(currency="BTC", amount=Decimal("0.00001")),),
    executed_at=None,
):
    return BrokerFill(
        provider="binance_spot",
        provider_fill_id=provider_fill_id,
        venue_order_id="12345",
        client_order_id="aq-client-1",
        instrument_id=instrument,
        side=side,
        quantity=Decimal(quantity),
        price=Decimal(price),
        fees=fees,
        executed_at=executed_at or START + timedelta(minutes=2),
    )


def _reconcile(
    *,
    opening=None,
    current=None,
    orders=None,
    fills=None,
    current_equity="1900",
):
    return reconcile_execution_session_activity(
        opening or [
            {"asset": "BTC", "available_quantity": "0.1", "locked_quantity": "0"},
            {"asset": "USDT", "available_quantity": "1000", "locked_quantity": "0"},
        ],
        current or {
            "accountType": "SPOT",
            "canTrade": True,
            "permissions": ["SPOT"],
            "balances": [
                {"asset": "BTC", "free": "0.10999", "locked": "0"},
                {"asset": "USDT", "free": "900", "locked": "0"},
            ],
        },
        orders if orders is not None else [_order()],
        fills if fills is not None else {"order-1": (_fill(),)},
        account_connection_id=CONNECTION_ID,
        account_credential_fingerprint=FINGERPRINT,
        session_started_at=START,
        utc_day_start=DAY_START,
        now=NOW,
        daily_baseline_equity=Decimal("2000"),
        current_equity=Decimal(current_equity),
    )


def test_session_fill_ledger_reconciles_base_quantity_quote_spend_and_fee():
    result = _reconcile()
    assert result.complete
    assert result.orders_today == 1
    assert result.daily_loss == Decimal("0.05")
    assert result.orders_reconciled == 1
    assert result.fills_reconciled == 1


def test_session_reconciliation_handles_sell_and_third_asset_fee():
    result = _reconcile(
        opening=[
            {"asset": "ETH", "available_quantity": "1", "locked_quantity": "0"},
            {"asset": "USDT", "available_quantity": "1000", "locked_quantity": "0"},
            {"asset": "BNB", "available_quantity": "1", "locked_quantity": "0"},
        ],
        current={
            "accountType": "SPOT",
            "canTrade": True,
            "permissions": ["SPOT"],
            "balances": [
                {"asset": "ETH", "free": "0.9", "locked": "0"},
                {"asset": "USDT", "free": "1100", "locked": "0"},
                {"asset": "BNB", "free": "0.9998", "locked": "0"},
            ],
        },
        orders=[_order(instrument="ETH/USDT", side="sell", executed="0.1", requested_quantity="0.1")],
        fills={
            "order-1": (
                _fill(
                    instrument="ETH/USDT",
                    side=Side.SELL,
                    quantity="0.1",
                    price="1000",
                    fees=(BrokerFee(currency="BNB", amount=Decimal("0.0002")),),
                ),
            )
        },
    )
    assert result.complete
    assert result.orders_today == 1
    assert result.daily_loss == Decimal("0.05")


def test_unexplained_external_balance_change_blocks_risk_evidence():
    current = {
        "accountType": "SPOT",
        "canTrade": True,
        "permissions": ["SPOT"],
        "balances": [
            {"asset": "BTC", "free": "0.10999", "locked": "0"},
            {"asset": "USDT", "free": "905", "locked": "0"},
        ],
    }
    result = _reconcile(current=current)
    assert not result.complete
    assert result.orders_today is None
    assert result.daily_loss is None
    assert "ACCOUNT_BALANCE_RECONCILIATION_FAILED" in result.rejection_codes
    assert any(row.asset == "USDT" for row in result.balance_differences)


def test_unresolved_or_unknown_order_blocks_session_reconciliation():
    result = _reconcile(orders=[_order(state=ExecutionState.UNKNOWN.value)])
    assert not result.complete
    assert result.orders_today is None
    assert "ORDER_LIFECYCLE_UNRESOLVED" in result.rejection_codes


def test_order_before_session_start_on_current_utc_day_blocks_evidence():
    result = _reconcile(orders=[_order(created_at=DAY_START + timedelta(minutes=5))])
    assert not result.complete
    assert "ORDER_EXISTS_BEFORE_SESSION_START_TODAY" in result.rejection_codes


def test_order_for_different_account_or_key_fingerprint_blocks_evidence():
    order = _order()
    order["account_credential_fingerprint"] = "b" * 64
    result = _reconcile(orders=[order])
    assert not result.complete
    assert "ORDER_ACCOUNT_IDENTITY_MISMATCH" in result.rejection_codes


def test_fill_quantity_must_equal_provider_cumulative_executed_quantity():
    result = _reconcile(orders=[_order(executed="0.02")])
    assert not result.complete
    assert "PROVIDER_FILL_QUANTITY_MISMATCH" in result.rejection_codes


def test_duplicate_provider_fill_ids_are_rejected():
    result = _reconcile(fills={"order-1": (_fill(), _fill())})
    assert not result.complete
    assert "DUPLICATE_PROVIDER_FILL" in result.rejection_codes


def test_session_without_orders_can_reconcile_unchanged_balances():
    current = {
        "accountType": "SPOT",
        "canTrade": True,
        "permissions": ["SPOT"],
        "balances": [
            {"asset": "BTC", "free": "0.1", "locked": "0"},
            {"asset": "USDT", "free": "1000", "locked": "0"},
        ],
    }
    result = _reconcile(current=current, orders=[], fills={})
    assert result.complete
    assert result.orders_today == 0
    assert result.fills_reconciled == 0
    assert result.daily_loss == Decimal("0.05")
