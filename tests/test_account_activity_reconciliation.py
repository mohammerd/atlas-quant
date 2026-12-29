from __future__ import annotations

from decimal import Decimal

import pytest

from atlas_quant.api.account_activity_reconciliation import (
    ActivityReconciliationError,
    SymbolActivityEvidence,
    reconcile_daily_account_activity,
)


START = 1_000
END = 2_000
_DEFAULT_UNIVERSE = object()


def order(order_id: int = 10, *, symbol: str = "BTCUSDT") -> dict[str, object]:
    return {"symbol": symbol, "orderId": order_id, "time": 1_500, "status": "FILLED"}


def fill(
    *,
    trade_id: int = 20,
    order_id: int = 10,
    symbol: str = "BTCUSDT",
    qty: str = "0.01",
    quote_qty: str = "900",
    commission: str = "0.9",
    commission_asset: str = "USDT",
    is_buyer: bool = True,
) -> dict[str, object]:
    return {
        "symbol": symbol,
        "id": trade_id,
        "orderId": order_id,
        "time": 1_600,
        "qty": qty,
        "quoteQty": quote_qty,
        "commission": commission,
        "commissionAsset": commission_asset,
        "isBuyer": is_buyer,
    }


def account(*balances: tuple[str, str, str]) -> dict[str, object]:
    return {
        "accountType": "SPOT",
        "canTrade": True,
        "permissions": ["SPOT"],
        "balances": [
            {"asset": asset, "free": free, "locked": locked}
            for asset, free, locked in balances
        ],
    }


def evidence(
    symbol: str = "BTCUSDT",
    *,
    orders: tuple[dict[str, object], ...] | None = None,
    fills: tuple[dict[str, object], ...] | None = None,
    orders_complete: bool = True,
    fills_complete: bool = True,
) -> SymbolActivityEvidence:
    return SymbolActivityEvidence(
        symbol=symbol,
        orders_complete=orders_complete,
        fills_complete=fills_complete,
        orders=(order(symbol=symbol),) if orders is None else orders,
        fills=(fill(symbol=symbol),) if fills is None else fills,
    )


def reconcile(
    *,
    baseline_assets: tuple[dict[str, object], ...] = ({"asset": "USDT", "total": "1000"},),
    current_account: dict[str, object] | None = None,
    activity: tuple[SymbolActivityEvidence, ...] | None = None,
    spot_symbol_universe: dict[str, tuple[str, str]] | None | object = _DEFAULT_UNIVERSE,
    baseline_equity: Decimal = Decimal("1000"),
    current_equity: Decimal = Decimal("999.1"),
):
    universe = (
        {"BTCUSDT": ("BTC", "USDT")}
        if spot_symbol_universe is _DEFAULT_UNIVERSE
        else spot_symbol_universe
    )
    return reconcile_daily_account_activity(
        baseline_assets,
        account(("BTC", "0.01", "0"), ("USDT", "99.1", "0"))
        if current_account is None
        else current_account,
        (evidence(),) if activity is None else activity,
        quote_currency="USDT",
        allowed_instrument_ids=("BTC/USDT",),
        start_time_ms=START,
        end_time_ms=END,
        baseline_equity=baseline_equity,
        current_equity=current_equity,
        spot_symbol_universe=universe,
    )


def test_buy_fill_reconciles_base_quote_and_quote_commission():
    result = reconcile()

    assert result.required_symbols == ("BTCUSDT",)
    assert result.activity_complete is True
    assert result.balances_reconciled is True
    assert result.risk_evidence_available is True
    assert result.daily_loss == Decimal("0.9")
    assert result.orders_today == 1
    assert result.rejection_codes == ()


def test_sell_fill_reconciles_base_and_quote_movements():
    result = reconcile(
        baseline_assets=(
            {"asset": "BTC", "total": "1"},
            {"asset": "USDT", "total": "0"},
        ),
        current_account=account(("BTC", "0.5", "0"), ("USDT", "49.75", "0")),
        activity=(
            evidence(
                orders=(order(),),
                fills=(
                    fill(
                        qty="0.5",
                        quote_qty="50",
                        commission="0.25",
                        commission_asset="USDT",
                        is_buyer=False,
                    ),
                ),
            ),
        ),
    )

    assert result.balances_reconciled is True
    assert result.daily_loss == Decimal("0.9")
    assert result.orders_today == 1


def test_third_asset_commission_is_reconciled_without_being_ignored():
    result = reconcile(
        baseline_assets=(
            {"asset": "USDT", "total": "1000"},
            {"asset": "BNB", "total": "0.01"},
        ),
        current_account=account(
            ("BTC", "0.01", "0"),
            ("USDT", "100", "0"),
            ("BNB", "0.009", "0"),
        ),
        activity=(
            evidence(
                orders=(order(),),
                fills=(
                    fill(
                        commission="0.001",
                        commission_asset="BNB",
                    ),
                ),
            ),
            evidence("BNBUSDT", orders=(), fills=()),
        ),
        spot_symbol_universe={
            "BTCUSDT": ("BTC", "USDT"),
            "BNBUSDT": ("BNB", "USDT"),
        },
        current_equity=Decimal("999.1"),
    )

    assert result.balances_reconciled is True
    assert result.risk_evidence_available is True


def test_unheld_spot_market_is_required_when_full_symbol_universe_is_supplied():
    universe = {
        "BTCUSDT": ("BTC", "USDT"),
        "ETHBTC": ("ETH", "BTC"),
    }
    result = reconcile(
        baseline_assets=({"asset": "USDT", "total": "1000"},),
        current_account=account(("USDT", "1000", "0")),
        activity=(
            evidence("BTCUSDT", orders=(), fills=()),
            evidence("ETHBTC", orders=(), fills=()),
        ),
        spot_symbol_universe=universe,
        baseline_equity=Decimal("1000"),
        current_equity=Decimal("1000"),
    )

    assert result.required_symbols == ("BTCUSDT", "ETHBTC")
    assert result.risk_evidence_available is True
    assert result.daily_loss == Decimal("0")
    assert result.orders_today == 0


def test_missing_symbol_history_blocks_daily_loss_and_order_count():
    result = reconcile(
        baseline_assets=({"asset": "USDT", "total": "1000"},),
        current_account=account(("USDT", "1000", "0")),
        activity=(evidence("BTCUSDT", orders=(), fills=()),),
        spot_symbol_universe={
            "BTCUSDT": ("BTC", "USDT"),
            "ETHBTC": ("ETH", "BTC"),
        },
        baseline_equity=Decimal("1000"),
        current_equity=Decimal("1000"),
    )

    assert result.missing_symbols == ("ETHBTC",)
    assert result.risk_evidence_available is False
    assert result.daily_loss is None
    assert result.orders_today is None
    assert "ACTIVITY_SYMBOL_COVERAGE_MISSING" in result.rejection_codes


def test_incomplete_feed_blocks_daily_risk_evidence():
    result = reconcile(
        activity=(
            evidence(
                orders=(order(),),
                fills=(fill(),),
                fills_complete=False,
            ),
        ),
    )

    assert result.incomplete_symbols == ("BTCUSDT",)
    assert result.daily_loss is None
    assert result.orders_today is None
    assert "ACTIVITY_HISTORY_INCOMPLETE" in result.rejection_codes


def test_external_cash_movement_or_unrecorded_trade_breaks_balance_reconciliation():
    result = reconcile(
        current_account=account(("BTC", "0.01", "0"), ("USDT", "199.1", "0")),
    )

    assert result.balances_reconciled is False
    assert result.risk_evidence_available is False
    assert result.daily_loss is None
    assert "ACCOUNT_BALANCE_RECONCILIATION_FAILED" in result.rejection_codes


def test_asset_vectors_do_not_establish_account_wide_activity_without_universe():
    result = reconcile(
        spot_symbol_universe=None,
    )

    assert result.activity_complete is True
    assert result.balances_reconciled is True
    assert result.account_scope_complete is False
    assert result.risk_evidence_available is False
    assert result.daily_loss is None
    assert result.orders_today is None
    assert "ACCOUNT_SYMBOL_UNIVERSE_NOT_PROVEN" in result.rejection_codes


def test_fill_must_match_a_recorded_order():
    with pytest.raises(ActivityReconciliationError, match="does not match"):
        reconcile(
            activity=(
                evidence(
                    orders=(order(order_id=11),),
                    fills=(fill(order_id=10),),
                ),
            ),
        )


def test_duplicate_order_conflict_and_out_of_window_events_fail_closed():
    conflicting = order() | {"status": "CANCELED"}
    with pytest.raises(ActivityReconciliationError, match="conflicting duplicate"):
        reconcile(
            activity=(
                evidence(orders=(order(), conflicting), fills=()),
            ),
        )

    outside = order() | {"time": END + 1}
    with pytest.raises(ActivityReconciliationError, match="outside"):
        reconcile(
            activity=(
                evidence(orders=(outside,), fills=()),
            ),
        )


def test_malformed_balances_universe_and_float_values_fail_closed():
    with pytest.raises(ActivityReconciliationError, match="exact decimal"):
        reconcile(baseline_assets=({"asset": "USDT", "total": 1000.0},))

    with pytest.raises(ActivityReconciliationError, match="invalid asset pair"):
        reconcile(
            spot_symbol_universe={"BTCUSDT": ("BTC", "USD")},
            activity=(evidence("BTCUSDT", orders=(), fills=()),),
        )

    with pytest.raises(ActivityReconciliationError, match="trade-enabled"):
        reconcile(current_account={"accountType": "SPOT", "canTrade": False, "balances": []})


def test_daily_loss_is_never_negative_after_a_profitable_day():
    result = reconcile(
        baseline_equity=Decimal("1000"),
        current_equity=Decimal("1050"),
    )

    assert result.daily_loss == Decimal("0")
