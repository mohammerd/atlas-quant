from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.research.backtest import BacktestConfig, run_backtest
from atlas_quant.research.strategies import BuyAndHold, MovingAverageTrend


def make_bars(prices: list[float]) -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = []
    for index, price in enumerate(prices):
        p = Decimal(str(price))
        bars.append(MarketBar(
            instrument_id="TEST", asset_class=AssetClass.EQUITY, venue="TEST_EXCHANGE",
            timestamp=start + timedelta(days=index), timeframe="1d",
            open=p, high=p * Decimal("1.01"), low=p * Decimal("0.99"), close=p,
            volume=Decimal("1000"), volume_unit="shares", currency="USD",
            volume_type=VolumeType.TRADED, source="test_fixture", adjustment="unadjusted",
        ))
    return bars


class EnterAfterFirstBar:
    name = "enter_after_first_bar"

    def target_weight(self, history):
        return 1.0


class InvalidShortStrategy:
    name = "invalid_short"

    def target_weight(self, history):
        return -1.0


class InvalidHighLeverage:
    name = "invalid_leverage"

    def target_weight(self, history):
        return 2.0


class PrefixProbe:
    name = "prefix_probe"

    def __init__(self):
        self.seen_lengths = []

    def target_weight(self, history):
        self.seen_lengths.append(len(history))
        return 0.0


def test_strategy_receives_only_history_prefixes():
    probe = PrefixProbe()
    run_backtest(make_bars([100, 101, 102, 103]), probe)
    assert probe.seen_lengths == [1, 2, 3, 4]


def test_signal_is_not_credited_with_return_before_next_close():
    result = run_backtest(
        make_bars([100, 110, 121]), EnterAfterFirstBar(),
        BacktestConfig(fee_bps=0, slippage_bps=0),
    )
    assert result.equity_curve[1].period_return == pytest.approx(0.0)
    assert result.equity_curve[1].position_at_close == pytest.approx(1.0)
    assert result.equity_curve[2].period_return == pytest.approx(0.10)


def test_buy_and_hold_benchmark_is_long_only():
    result = run_backtest(
        make_bars([100, 101, 103, 102]), BuyAndHold(),
        BacktestConfig(initial_position=1.0),
    )
    assert all(0.0 <= point.position_at_close <= 1.0 for point in result.equity_curve)
    assert result.metrics.average_exposure > 0.5


def test_fees_and_slippage_reduce_equity():
    bars = make_bars([100, 100, 110, 110, 100])
    gross = run_backtest(
        bars, BuyAndHold(), BacktestConfig(fee_bps=0, slippage_bps=0, initial_position=1.0)
    )
    net = run_backtest(
        bars, BuyAndHold(), BacktestConfig(fee_bps=10, slippage_bps=10, initial_position=1.0)
    )
    assert net.equity_curve[-1].equity < gross.equity_curve[-1].equity
    assert net.metrics.total_transaction_cost > 0


def test_moving_average_strategy_is_long_or_cash():
    strategy = MovingAverageTrend(fast_window=3, slow_window=5)
    bars = make_bars([100, 99, 98, 99, 101, 103, 105, 107, 108])
    targets = [strategy.target_weight(bars[:index]) for index in range(1, len(bars) + 1)]
    assert set(targets).issubset({0.0, 1.0})


def test_moving_average_rejects_invalid_windows():
    with pytest.raises(ValueError):
        MovingAverageTrend(fast_window=5, slow_window=5)


@pytest.mark.parametrize("strategy", [InvalidShortStrategy(), InvalidHighLeverage()])
def test_invalid_target_weights_are_rejected(strategy):
    with pytest.raises(ValueError, match="target weight"):
        run_backtest(make_bars([100, 101, 102]), strategy)


def test_backtest_rejects_multiple_instruments():
    bars = make_bars([100, 101, 102])
    bars[2] = replace(bars[2], instrument_id="OTHER")
    with pytest.raises(ValueError, match="one instrument"):
        run_backtest(bars, BuyAndHold())


def test_backtest_requires_minimum_history():
    with pytest.raises(ValueError, match="at least three bars"):
        run_backtest(make_bars([100, 101]), BuyAndHold())


def test_backtest_rejects_non_positive_close():
    bars = make_bars([100, 101, 102])
    bars[1] = replace(
        bars[1], open=Decimal("0"), high=Decimal("1"),
        low=Decimal("0"), close=Decimal("0"),
    )
    with pytest.raises(ValueError, match="finite and positive"):
        run_backtest(bars, BuyAndHold())


def test_metrics_include_drawdown_and_zero_hurdle_sharpe():
    result = run_backtest(
        make_bars([100, 110, 105, 115, 100]), BuyAndHold(),
        BacktestConfig(initial_position=1.0),
    )
    assert result.metrics.max_drawdown > 0
    assert result.metrics.zero_hurdle_sharpe is not None
    assert result.metrics.periods == 4


def test_cost_configuration_cannot_consume_all_capital():
    with pytest.raises(ValueError, match="below 10,000"):
        BacktestConfig(fee_bps=10_000, slippage_bps=0)


def test_initial_benchmark_position_pays_entry_cost_at_start():
    result = run_backtest(
        make_bars([100, 105, 110]), BuyAndHold(),
        BacktestConfig(fee_bps=10, slippage_bps=10, initial_position=1.0),
    )
    assert result.equity_curve[0].traded_weight == pytest.approx(1.0)
    assert result.equity_curve[0].transaction_cost > 0
    assert result.metrics.total_transaction_cost >= result.equity_curve[0].transaction_cost
