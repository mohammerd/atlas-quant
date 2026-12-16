from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import ReviewStatus, ShariahReview
from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.paper.contracts import PaperOrderStatus
from atlas_quant.paper.ledger import InsufficientCashError, LedgerError, PaperLedger
from atlas_quant.paper.risk import RiskConfig
from atlas_quant.paper.strategy_runner import PaperSimulationConfig, run_paper_strategy

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)


class AlwaysLong:
    name = "always_long"

    def __init__(self):
        self.history_lengths = []

    def target_weight(self, history):
        self.history_lengths.append(len(history))
        return 1.0


class EnterThenExit:
    name = "enter_then_exit"

    def target_weight(self, history):
        return 1.0 if len(history) == 1 else 0.0


class InvalidWeight:
    name = "invalid_weight"

    def target_weight(self, history):
        return 1.5


def make_bars(prices=(100, 100, 100, 100), *, asset_class=AssetClass.EQUITY):
    bars = []
    for index, raw_price in enumerate(prices):
        price = Decimal(str(raw_price))
        bars.append(MarketBar(
            instrument_id="ABC",
            asset_class=asset_class,
            venue="TEST_SPOT" if asset_class is AssetClass.CRYPTO else "TEST_EXCHANGE",
            timestamp=NOW + timedelta(days=index),
            timeframe="1d",
            open=price,
            high=price + Decimal("1"),
            low=price - Decimal("1"),
            close=price,
            volume=Decimal("1000"),
            volume_unit="BTC" if asset_class is AssetClass.CRYPTO else "shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="test_fixture_only",
            adjustment="split_adjusted_test_fixture",
        ))
    return bars


def make_review():
    return ShariahReview(
        instrument_id="ABC",
        status=ReviewStatus.APPROVED,
        reviewer="TEST FIXTURE ONLY",
        methodology="TEST FIXTURE ONLY",
        decision_reference="TEST-ONLY-NOT-ADVISER-APPROVAL",
        reviewed_at=NOW - timedelta(days=1),
        expires_at=NOW + timedelta(days=30),
        transaction_scope="spot",
    )


def run(tmp_path, strategy, *, reviews=None, config=None, prices=(100, 100, 100, 100)):
    ledger = PaperLedger(tmp_path / "paper-simulation.sqlite3")
    return run_paper_strategy(
        make_bars(prices),
        strategy,
        ledger,
        account_id="paper-sim-test",
        reviews=reviews,
        config=config or PaperSimulationConfig(),
    )


def test_strategy_runner_uses_historical_prefix_and_fills_next_bar(tmp_path):
    strategy = AlwaysLong()
    result = run(tmp_path, strategy, reviews={"ABC": make_review()})

    assert strategy.history_lengths == [1, 2, 3]
    assert len(result.snapshots) == 4
    assert result.accepted_order_count == 2
    assert result.filled_order_count == 2
    assert len(result.fills) == 2
    assert result.fills[0].filled_at == NOW + timedelta(days=1)
    assert result.fills[1].filled_at == NOW + timedelta(days=2)
    assert result.fills[0].price > make_bars()[1].close
    assert result.fills[0].fee_amount > 0
    assert all(point.risk_limited_weight <= Decimal("0.20") for point in result.target_weights)
    assert all(point.requested_weight == Decimal("1.0") for point in result.target_weights)
    assert result.audit_chain_verified is True


class BuyThenExitAfterAction:
    name = "buy_then_exit_after_action"

    def __init__(self):
        self.seen_closes = []

    def target_weight(self, history):
        self.seen_closes.append(tuple(bar.close for bar in history))
        return Decimal("1") if len(history) <= 2 else Decimal("0")


def test_runner_applies_split_and_dividend_before_ex_date_fill_and_revalues_history(
    tmp_path,
):
    from atlas_quant.data.corporate_actions import (
        CashDividend,
        CorporateActionCoverageStatus,
        EquityCorporateActionSnapshot,
        StockSplit,
    )

    bars = make_bars(prices=(100, 102, 50, 51, 52))
    bars = [
        MarketBar(
            instrument_id=bar.instrument_id,
            asset_class=bar.asset_class,
            venue=bar.venue,
            timestamp=bar.timestamp,
            timeframe=bar.timeframe,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
            volume_unit=bar.volume_unit,
            currency=bar.currency,
            volume_type=bar.volume_type,
            source=bar.source,
            adjustment="unadjusted",
        )
        for bar in bars
    ]
    ex_date = bars[2].timestamp.date()
    payment_date = bars[4].timestamp.date()
    snapshot = EquityCorporateActionSnapshot(
        instrument_id="ABC",
        provider="test_corporate_actions",
        coverage_start=bars[0].timestamp.date(),
        coverage_end=bars[-1].timestamp.date(),
        retrieved_at=NOW + timedelta(days=2),
        coverage_status=CorporateActionCoverageStatus.COMPLETE,
        events=(
            CashDividend(
                event_id="dividend-on-split-date",
                instrument_id="ABC",
                ex_date=ex_date,
                payment_date=payment_date,
                gross_amount_per_share=Decimal("0.50"),
                currency="USD",
                source="test_actions",
                source_revision="v1",
            ),
            StockSplit(
                event_id="two-for-one",
                instrument_id="ABC",
                ex_date=ex_date,
                new_shares_per_old_share=Decimal("2"),
                source="test_actions",
                source_revision="v1",
            ),
        ),
    )
    strategy = BuyThenExitAfterAction()
    ledger = PaperLedger(tmp_path / "corporate-action-runner.sqlite3")
    result = run_paper_strategy(
        bars,
        strategy,
        ledger,
        account_id="paper-action-run",
        reviews={"ABC": make_review()},
        corporate_actions=snapshot,
    )

    # The same-day split cancels the previous-close open order and is applied
    # before the dividend entitlement is calculated.
    cancelled_orders = [
        order for order in result.orders
        if order.status is PaperOrderStatus.CANCELLED
    ]
    assert len(cancelled_orders) == 1
    assert cancelled_orders[0].intent.proposal.side.value == "buy"
    assert result.corporate_action_snapshot_sha256 == snapshot.sha256
    assert result.corporate_actions_applied == (
        "test_actions:two-for-one",
        "test_actions:dividend-on-split-date",
    )

    # Past raw bars are restated into current share units only after the split
    # becomes effective; no future adjustment is exposed before that date.
    assert strategy.seen_closes[0] == (Decimal("100"),)
    assert strategy.seen_closes[1] == (Decimal("100"), Decimal("102"))
    assert strategy.seen_closes[2] == (
        Decimal("50"), Decimal("51"), Decimal("50")
    )

    split_snapshot = result.snapshots[2]
    prior_snapshot = result.snapshots[1]
    assert split_snapshot.positions[0].quantity == Decimal("20")
    assert split_snapshot.positions[0].cost_basis == prior_snapshot.positions[0].cost_basis
    assert split_snapshot.dividend_receivables[0].amount == (
        split_snapshot.positions[0].quantity * Decimal("0.50")
    )
    assert (
        split_snapshot.cash_balances[0].settled_amount
        == prior_snapshot.cash_balances[0].settled_amount
    )

    # The following sell does not cancel the ex-date entitlement; the payment
    # is then transferred to cash once on the payment date.
    assert len(result.fills) == 2
    assert result.fills[0].quantity == Decimal("10")
    assert result.fills[1].quantity == Decimal("20")
    assert result.snapshots[-1].positions == ()
    assert result.snapshots[-1].dividend_receivables == ()
    assert result.snapshots[-1].cash_balances[0].settled_amount > (
        split_snapshot.cash_balances[0].settled_amount
        + split_snapshot.dividend_receivables[0].amount
    )
    assert result.audit_chain_verified is True


def test_runner_rejects_corporate_action_ex_date_missing_from_bars(tmp_path):
    from datetime import date
    from atlas_quant.data.corporate_actions import (
        CorporateActionCoverageStatus,
        EquityCorporateActionSnapshot,
        StockSplit,
    )

    bars = [
        replace(bar, adjustment="unadjusted")
        for bar in make_bars(prices=(100, 101, 102, 103))
    ]
    bars[2] = replace(bars[2], timestamp=NOW + timedelta(days=3))
    bars[3] = replace(bars[3], timestamp=NOW + timedelta(days=4))
    snapshot = EquityCorporateActionSnapshot(
        instrument_id="ABC",
        provider="test_corporate_actions",
        coverage_start=NOW.date(),
        coverage_end=(NOW + timedelta(days=4)).date(),
        retrieved_at=NOW,
        coverage_status=CorporateActionCoverageStatus.COMPLETE,
        events=(
            StockSplit(
                event_id="missing-ex-date",
                instrument_id="ABC",
                ex_date=date(2026, 12, 18),
                new_shares_per_old_share=Decimal("2"),
                source="test_actions",
                source_revision="v1",
            ),
        ),
    )
    ledger = PaperLedger(tmp_path / "missing-action-date.sqlite3")
    with pytest.raises(ValueError, match="ex-date is missing from market bars"):
        run_paper_strategy(
            bars,
            AlwaysLong(),
            ledger,
            account_id="paper-missing-action-date",
            corporate_actions=snapshot,
        )


def test_runner_rejects_split_adjusted_bars_when_corporate_actions_are_supplied(tmp_path):
    from atlas_quant.data.corporate_actions import (
        CorporateActionCoverageStatus,
        EquityCorporateActionSnapshot,
    )

    snapshot = EquityCorporateActionSnapshot(
        instrument_id="ABC",
        provider="test_corporate_actions",
        coverage_start=NOW.date(),
        coverage_end=(NOW + timedelta(days=3)).date(),
        retrieved_at=NOW,
        coverage_status=CorporateActionCoverageStatus.COMPLETE,
        events=(),
    )
    ledger = PaperLedger(tmp_path / "adjusted-bars.sqlite3")
    with pytest.raises(ValueError, match="raw unadjusted OHLCV"):
        run_paper_strategy(
            make_bars(),
            AlwaysLong(),
            ledger,
            account_id="paper-adjusted-bars",
            corporate_actions=snapshot,
        )


def test_crypto_spot_runs_through_the_existing_paper_strategy_runner(tmp_path):
    bars = make_bars(asset_class=AssetClass.CRYPTO)
    ledger = PaperLedger(tmp_path / "crypto-paper-simulation.sqlite3")

    result = run_paper_strategy(
        bars,
        AlwaysLong(),
        ledger,
        account_id="crypto-paper-sim-test",
    )

    assert result.accepted_order_count > 0
    assert result.filled_order_count > 0
    assert result.fills[0].instrument_id == "ABC"
    assert result.audit_chain_verified is True


def test_strategy_runner_requires_shariah_review_and_fails_closed(tmp_path):
    result = run(tmp_path, AlwaysLong())
    assert result.rejected_order_count == 3
    assert result.accepted_order_count == 0
    assert result.fills == ()
    assert all(not decision.allowed for decision in result.pretrade_decisions)
    assert all(
        decision.compliance_decision.code == "missing_shariah_review"
        for decision in result.pretrade_decisions
    )
    assert result.snapshots[-1].equity == Decimal("10000")
    assert result.audit_chain_verified is True


def test_strategy_runner_records_buy_then_sell_through_ledger(tmp_path):
    result = run(
        tmp_path,
        EnterThenExit(),
        reviews={"ABC": make_review()},
    )
    assert len(result.fills) == 2
    assert result.fills[0].side.value == "buy"
    assert result.fills[1].side.value == "sell"
    assert result.snapshots[-1].positions == ()
    assert result.audit_chain_verified is True


def test_strategy_runner_rejects_invalid_strategy_weight(tmp_path):
    ledger = PaperLedger(tmp_path / "invalid-weight.sqlite3")
    with pytest.raises(ValueError, match="between 0 and 1"):
        run_paper_strategy(
            make_bars(),
            InvalidWeight(),
            ledger,
            account_id="paper-invalid-weight",
            reviews={"ABC": make_review()},
        )


def test_strategy_runner_requires_fresh_account_for_reproducibility(tmp_path):
    ledger = PaperLedger(tmp_path / "existing-account.sqlite3")
    ledger.create_account(
        "paper-sim-test",
        base_currency="USD",
        opening_cash={"USD": Decimal("10000")},
        created_at=NOW,
    )
    with pytest.raises(LedgerError, match="fresh account id"):
        run_paper_strategy(
            make_bars(),
            AlwaysLong(),
            ledger,
            account_id="paper-sim-test",
            reviews={"ABC": make_review()},
        )


def test_strategy_runner_manual_halt_records_rejected_intents(tmp_path):
    config = PaperSimulationConfig(
        manual_halt=True,
        manual_halt_reason="Test-only operator halt",
    )
    result = run(
        tmp_path,
        AlwaysLong(),
        reviews={"ABC": make_review()},
        config=config,
    )
    assert result.rejected_order_count == 3
    assert all(
        "manual_halt_active" in decision.risk_decision.rejection_codes
        for decision in result.pretrade_decisions
    )


def test_daily_loss_limit_resets_at_the_next_utc_session(tmp_path):
    risk = RiskConfig(
        max_order_notional_base=Decimal("1000"),
        max_instrument_allocation_ratio=Decimal("0.20"),
        max_gross_exposure_ratio=Decimal("1.00"),
        max_daily_loss_ratio=Decimal("0.02"),
        max_drawdown_ratio=Decimal("0.10"),
        estimated_fee_bps=Decimal("0"),
    )
    config = PaperSimulationConfig(
        initial_cash=Decimal("10000"),
        fee_bps=Decimal("0"),
        slippage_bps=Decimal("0"),
        risk_config=risk,
    )
    result = run(
        tmp_path,
        AlwaysLong(),
        reviews={"ABC": make_review()},
        config=config,
        prices=(100, 70, 40, 40, 40, 40),
    )

    assert len(result.pretrade_decisions) >= 4
    first_day_loss = result.pretrade_decisions[2]
    next_day = result.pretrade_decisions[3]

    assert first_day_loss.allowed is False
    assert "daily_loss_limit_breached" in first_day_loss.risk_decision.rejection_codes
    assert next_day.allowed is True
    assert "daily_loss_limit_breached" not in next_day.risk_decision.rejection_codes
    assert result.audit_chain_verified is True


def test_strategy_runner_rejects_mixed_instruments_and_unordered_bars(tmp_path):
    ledger = PaperLedger(tmp_path / "bad-bars.sqlite3")
    mixed = make_bars()
    mixed[2] = MarketBar(
        instrument_id="XYZ",
        asset_class=AssetClass.EQUITY,
        venue="TEST_EXCHANGE",
        timestamp=mixed[2].timestamp,
        timeframe="1d",
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1000"),
        volume_unit="shares",
        currency="USD",
        volume_type=VolumeType.TRADED,
        source="test_fixture_only",
        adjustment="split_adjusted_test_fixture",
    )
    with pytest.raises(ValueError, match="one instrument"):
        run_paper_strategy(
            mixed, AlwaysLong(), ledger,
            account_id="paper-mixed", reviews={"ABC": make_review()},
        )

    ledger2 = PaperLedger(tmp_path / "unordered-bars.sqlite3")
    unordered = make_bars()
    unordered[2] = replace_bar_timestamp(unordered[2], NOW + timedelta(hours=1))
    with pytest.raises(ValueError, match="strictly increasing"):
        run_paper_strategy(
            unordered, AlwaysLong(), ledger2,
            account_id="paper-unordered", reviews={"ABC": make_review()},
        )


def replace_bar_timestamp(bar, timestamp):
    return MarketBar(
        instrument_id=bar.instrument_id,
        asset_class=bar.asset_class,
        venue=bar.venue,
        timestamp=timestamp,
        timeframe=bar.timeframe,
        open=bar.open,
        high=bar.high,
        low=bar.low,
        close=bar.close,
        volume=bar.volume,
        volume_unit=bar.volume_unit,
        currency=bar.currency,
        volume_type=bar.volume_type,
        source=bar.source,
        adjustment=bar.adjustment,
    )


def test_strategy_runner_drawdown_breaker_blocks_follow_up_orders(tmp_path):
    risk = RiskConfig(
        max_order_notional_base=Decimal("5000"),
        max_instrument_allocation_ratio=Decimal("0.50"),
        max_gross_exposure_ratio=Decimal("1.00"),
        max_daily_loss_ratio=Decimal("1.00"),
        max_drawdown_ratio=Decimal("0.10"),
        estimated_fee_bps=Decimal("0"),
    )
    config = PaperSimulationConfig(
        initial_cash=Decimal("10000"),
        fee_bps=Decimal("0"),
        slippage_bps=Decimal("0"),
        risk_config=risk,
    )

    result = run(
        tmp_path,
        AlwaysLong(),
        reviews={"ABC": make_review()},
        config=config,
        prices=(100, 100, 2, 2, 2),
    )

    drawdown_decision = result.pretrade_decisions[1]
    assert result.snapshots[2].equity == Decimal("5100")
    assert result.max_drawdown > Decimal("0.10")
    assert drawdown_decision.allowed is False
    assert (
        "maximum_drawdown_breached"
        in drawdown_decision.risk_decision.rejection_codes
    )
    assert result.filled_order_count == 1
    assert result.rejected_order_count == 2
    assert len(result.fills) == 1
    assert result.audit_chain_verified is True


def test_strategy_runner_fails_closed_on_unaffordable_next_bar_gap(tmp_path):
    risk = RiskConfig(
        max_order_notional_base=Decimal("1000"),
        max_instrument_allocation_ratio=Decimal("1.00"),
        max_gross_exposure_ratio=Decimal("1.00"),
        max_daily_loss_ratio=Decimal("1.00"),
        max_drawdown_ratio=Decimal("1.00"),
        estimated_fee_bps=Decimal("0"),
    )
    config = PaperSimulationConfig(
        initial_cash=Decimal("1000"),
        fee_bps=Decimal("0"),
        slippage_bps=Decimal("0"),
        risk_config=risk,
    )
    ledger = PaperLedger(tmp_path / "next-bar-gap.sqlite3")

    with pytest.raises(InsufficientCashError, match="insufficient"):
        run_paper_strategy(
            make_bars((10, 20, 20)),
            AlwaysLong(),
            ledger,
            account_id="paper-gap-case",
            reviews={"ABC": make_review()},
            config=config,
        )

    assert ledger.get_fills("paper-gap-case") == ()
    assert (
        ledger.get_cash_balances("paper-gap-case")[0].settled_amount
        == Decimal("1000")
    )
    order = ledger.get_order("paper-gap-case", "paper-gap-case-000000-order")
    assert order is not None
    assert order.status is PaperOrderStatus.ACCEPTED
    assert ledger.verify_audit_chain("paper-gap-case") is True
