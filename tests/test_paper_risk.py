from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import (
    CashBalance,
    OrderIntent,
    PortfolioSnapshot,
    Position,
    RiskOutcome,
)
from atlas_quant.paper.risk import (
    MarketDataStatus,
    RiskConfig,
    RiskContext,
    RiskEngine,
)

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)


def make_intent(*, side=Side.BUY, quantity="1", reference_price="100", quote="USD"):
    return OrderIntent(
        intent_id=f"intent-{side.value}",
        proposal=TradeProposal(
            instrument_id="ABC",
            asset_class=AssetClass.EQUITY,
            side=side,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
            ownership_confirmed=side is Side.SELL,
            possession_confirmed=side is Side.SELL,
        ),
        quantity=Decimal(quantity),
        quote_currency=quote,
        strategy_id="baseline",
        strategy_version="1.0",
        proposed_at=NOW,
        reference_price=Decimal(reference_price) if reference_price is not None else None,
    )


def make_snapshot(
    *,
    equity="1000",
    cash="1000",
    gross="0",
    positions=(),
):
    return PortfolioSnapshot(
        snapshot_id="snapshot-risk",
        captured_at=NOW,
        base_currency="USD",
        cash_balances=(CashBalance("USD", Decimal(cash)),),
        positions=tuple(positions),
        equity=Decimal(equity),
        gross_exposure=Decimal(gross),
        realized_pnl=Decimal("0"),
        unrealized_pnl=Decimal("0"),
    )


def make_context(**changes):
    values = {
        "portfolio": make_snapshot(),
        "now": NOW,
        "market_data_status": MarketDataStatus.VALID,
        "market_data_timestamp": NOW - timedelta(minutes=5),
        "session_start_equity": Decimal("1000"),
        "peak_equity": Decimal("1000"),
    }
    values.update(changes)
    return RiskContext(**values)


def test_valid_cash_funded_equity_buy_passes_risk_gate():
    result = RiskEngine().evaluate(
        make_intent(),
        make_context(),
        decision_id="risk-valid",
    )
    assert result.outcome is RiskOutcome.APPROVED
    assert result.rejection_codes == ()
    assert "max_order_notional" in result.applied_rules
    assert "max_gross_exposure" in result.applied_rules


@pytest.mark.parametrize(
    ("status", "expected_code"),
    [
        (MarketDataStatus.MISSING, "market_data_missing"),
        (MarketDataStatus.STALE, "market_data_stale"),
        (MarketDataStatus.DUPLICATE, "market_data_duplicate"),
        (MarketDataStatus.OUT_OF_ORDER, "market_data_out_of_order"),
        (MarketDataStatus.INVALID, "market_data_invalid"),
    ],
)
def test_non_valid_market_data_fails_closed(status, expected_code):
    result = RiskEngine().evaluate(
        make_intent(),
        make_context(market_data_status=status),
        decision_id="risk-bad-market",
    )
    assert result.outcome is RiskOutcome.REJECTED
    assert expected_code in result.rejection_codes


def test_missing_market_data_timestamp_is_rejected():
    result = RiskEngine().evaluate(
        make_intent(),
        make_context(market_data_timestamp=None),
        decision_id="risk-no-market-time",
    )
    assert "market_data_timestamp_missing" in result.rejection_codes


def test_future_and_stale_market_data_are_rejected():
    future = RiskEngine().evaluate(
        make_intent(),
        make_context(market_data_timestamp=NOW + timedelta(seconds=1)),
        decision_id="risk-future-data",
    )
    stale = RiskEngine().evaluate(
        make_intent(),
        make_context(market_data_timestamp=NOW - timedelta(days=3)),
        decision_id="risk-stale-data",
    )
    assert "market_data_timestamp_in_future" in future.rejection_codes
    assert "market_data_stale" in stale.rejection_codes


def test_manual_halt_blocks_even_valid_order():
    result = RiskEngine().evaluate(
        make_intent(),
        make_context(manual_halt=True, manual_halt_reason="Operator halt"),
        decision_id="risk-halted",
    )
    assert "manual_halt_active" in result.rejection_codes


def test_order_notional_limit_is_enforced():
    engine = RiskEngine(RiskConfig(max_order_notional_base=Decimal("50")))
    result = engine.evaluate(make_intent(quantity="1"), make_context(), decision_id="risk-size")
    assert "max_order_notional_exceeded" in result.rejection_codes


def test_missing_reference_price_is_rejected():
    result = RiskEngine().evaluate(
        make_intent(reference_price=None),
        make_context(),
        decision_id="risk-no-reference",
    )
    assert "reference_price_missing" in result.rejection_codes


def test_available_cash_includes_estimated_fee():
    context = make_context(portfolio=make_snapshot(cash="100", equity="100"))
    result = RiskEngine().evaluate(
        make_intent(quantity="1", reference_price="100"),
        context,
        decision_id="risk-insufficient-cash",
    )
    assert "insufficient_available_cash" in result.rejection_codes


def test_buy_respects_reserved_cash():
    snapshot = replace(
        make_snapshot(),
        cash_balances=(CashBalance("USD", Decimal("1000"), Decimal("950")),),
    )
    result = RiskEngine().evaluate(
        make_intent(quantity="1", reference_price="100"),
        make_context(portfolio=snapshot),
        decision_id="risk-reserved-cash",
    )
    assert "insufficient_available_cash" in result.rejection_codes


def test_instrument_allocation_limit_is_enforced():
    result = RiskEngine().evaluate(
        make_intent(quantity="3"),
        make_context(),
        decision_id="risk-instrument-allocation",
    )
    assert "max_instrument_allocation_exceeded" in result.rejection_codes


def test_gross_exposure_limit_is_enforced():
    result = RiskEngine(RiskConfig(max_gross_exposure_ratio=Decimal("0.50"))).evaluate(
        make_intent(quantity="6"),
        make_context(),
        decision_id="risk-gross-exposure",
    )
    assert "max_gross_exposure_exceeded" in result.rejection_codes


def test_daily_loss_and_drawdown_circuit_breakers():
    daily = RiskEngine().evaluate(
        make_intent(),
        make_context(
            portfolio=make_snapshot(equity="970", cash="970"),
        ),
        decision_id="risk-daily-loss",
    )
    drawdown = RiskEngine().evaluate(
        make_intent(),
        make_context(
            portfolio=make_snapshot(equity="880", cash="880"),
            peak_equity=Decimal("1000"),
        ),
        decision_id="risk-drawdown",
    )
    assert "daily_loss_limit_breached" in daily.rejection_codes
    assert "maximum_drawdown_breached" in drawdown.rejection_codes


def test_max_orders_per_hour_and_cooldown_are_enforced():
    too_many = RiskEngine(RiskConfig(max_orders_per_hour=2)).evaluate(
        make_intent(),
        make_context(recent_order_times=(
            NOW - timedelta(minutes=2),
            NOW - timedelta(minutes=1),
        )),
        decision_id="risk-frequency",
    )
    cooldown = RiskEngine().evaluate(
        make_intent(),
        make_context(recent_order_times=(NOW - timedelta(seconds=5),)),
        decision_id="risk-cooldown",
    )
    assert "max_order_frequency_exceeded" in too_many.rejection_codes
    assert "order_cooldown_active" in cooldown.rejection_codes


def test_future_recent_order_timestamp_is_rejected():
    result = RiskEngine().evaluate(
        make_intent(),
        make_context(recent_order_times=(NOW + timedelta(seconds=1),)),
        decision_id="risk-future-order",
    )
    assert "future_order_timestamp" in result.rejection_codes


def test_non_base_quote_requires_explicit_fx_rate():
    no_rate = RiskEngine().evaluate(
        make_intent(quote="EUR"),
        make_context(),
        decision_id="risk-fx-missing",
    )
    with_rate = RiskEngine().evaluate(
        make_intent(quote="EUR"),
        make_context(
            portfolio=replace(
                make_snapshot(),
                cash_balances=(CashBalance("EUR", Decimal("1000")),),
            ),
            fx_rates=(("EUR", Decimal("1.1")),),
        ),
        decision_id="risk-fx-present",
    )
    assert "quote_currency_fx_rate_missing" in no_rate.rejection_codes
    assert with_rate.outcome is RiskOutcome.APPROVED


def test_sell_cannot_exceed_recorded_long_position():
    position = Position(
        instrument_id="ABC",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal("1"),
        average_entry_price=Decimal("90"),
        mark_price=Decimal("100"),
        quote_currency="USD",
        marked_at=NOW,
    )
    context = make_context(
        portfolio=make_snapshot(
            equity="1000",
            cash="900",
            gross="100",
            positions=(position,),
        )
    )
    result = RiskEngine().evaluate(
        make_intent(side=Side.SELL, quantity="2"),
        context,
        decision_id="risk-oversell",
    )
    assert "sell_exceeds_owned_position" in result.rejection_codes


def test_sell_cannot_use_exchange_locked_position_units():
    position = Position(
        instrument_id="ABC",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal("2"),
        available_quantity=Decimal("0.5"),
        average_entry_price=Decimal("90"),
        mark_price=Decimal("100"),
        quote_currency="USD",
        marked_at=NOW,
    )
    context = make_context(
        portfolio=make_snapshot(
            equity="1000",
            cash="800",
            gross="200",
            positions=(position,),
        )
    )
    result = RiskEngine().evaluate(
        make_intent(side=Side.SELL, quantity="1"),
        context,
        decision_id="risk-sell-locked",
    )
    assert result.outcome is RiskOutcome.REJECTED
    assert "sell_exceeds_owned_position" in result.rejection_codes


def test_position_rejects_available_quantity_above_total_quantity():
    with pytest.raises(ValueError, match="available_quantity cannot exceed"):
        Position(
            instrument_id="ABC",
            asset_class=AssetClass.EQUITY,
            quantity=Decimal("1"),
            available_quantity=Decimal("1.1"),
            average_entry_price=Decimal("90"),
            mark_price=Decimal("100"),
            quote_currency="USD",
            marked_at=NOW,
        )


def test_sell_within_owned_position_can_pass():
    position = Position(
        instrument_id="ABC",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal("2"),
        average_entry_price=Decimal("90"),
        mark_price=Decimal("100"),
        quote_currency="USD",
        marked_at=NOW,
    )
    context = make_context(
        portfolio=make_snapshot(
            equity="1000",
            cash="800",
            gross="200",
            positions=(position,),
        )
    )
    result = RiskEngine().evaluate(
        make_intent(side=Side.SELL, quantity="1"),
        context,
        decision_id="risk-sell-owned",
    )
    assert result.outcome is RiskOutcome.APPROVED


def test_risk_configuration_rejects_zero_loss_threshold_and_bad_limits():
    with pytest.raises(ValueError, match="max_daily_loss_ratio"):
        RiskConfig(max_daily_loss_ratio=Decimal("0"))
    with pytest.raises(ValueError, match="positive integer"):
        RiskConfig(max_orders_per_hour=0)



def test_asset_class_allocation_limit_includes_existing_positions():
    position = Position(
        instrument_id="OLD-EQUITY",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal("2.5"),
        average_entry_price=Decimal("100"),
        mark_price=Decimal("100"),
        quote_currency="USD",
        marked_at=NOW,
    )
    snapshot = make_snapshot(
        equity="1000",
        cash="750",
        gross="250",
        positions=(position,),
    )
    result = RiskEngine(
        RiskConfig(max_asset_class_allocation_ratio=Decimal("0.30"))
    ).evaluate(
        make_intent(quantity="1", reference_price="100"),
        make_context(portfolio=snapshot),
        decision_id="risk-asset-class-limit",
    )
    assert "max_asset_class_allocation_exceeded" in result.rejection_codes


def test_asset_class_allocation_includes_pending_same_timestamp_exposure():
    result = RiskEngine(
        RiskConfig(max_asset_class_allocation_ratio=Decimal("0.30"))
    ).evaluate(
        make_intent(quantity="1", reference_price="100"),
        make_context(
            pending_asset_class_exposure_base=((AssetClass.EQUITY, Decimal("250")),)
        ),
        decision_id="risk-pending-asset-class-limit",
    )
    assert "max_asset_class_allocation_exceeded" in result.rejection_codes


def test_asset_class_risk_rejects_missing_valuation_rate_for_existing_holdings():
    other_position = Position(
        instrument_id="OLD-CRYPTO",
        asset_class=AssetClass.CRYPTO,
        quantity=Decimal("1"),
        average_entry_price=Decimal("100"),
        mark_price=Decimal("100"),
        quote_currency="USDT",
        marked_at=NOW,
    )
    snapshot = make_snapshot(
        equity="1000",
        cash="900",
        gross="100",
        positions=(other_position,),
    )
    intent = replace(
        make_intent(quantity="1", reference_price="100"),
        proposal=replace(
            make_intent().proposal,
            asset_class=AssetClass.CRYPTO,
        ),
        quote_currency="USD",
    )
    result = RiskEngine().evaluate(
        intent,
        make_context(portfolio=snapshot),
        decision_id="risk-asset-class-missing-rate",
    )
    assert "asset_class_fx_rate_missing" in result.rejection_codes
