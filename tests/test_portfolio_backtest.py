from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.research.portfolio import PortfolioConfig, run_portfolio_backtest


def make_bars(
    instrument_id: str,
    prices: list[float],
    *,
    start_day: int = 0,
    currency: str = "USD",
    timeframe: str = "1d",
) -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=start_day)
    bars = []
    for index, price in enumerate(prices):
        close = Decimal(str(price))
        bars.append(MarketBar(
            instrument_id=instrument_id,
            asset_class=AssetClass.EQUITY,
            venue=f"{instrument_id}_EXCHANGE",
            timestamp=start + timedelta(days=index),
            timeframe=timeframe,
            open=close,
            high=close * Decimal("1.01"),
            low=close * Decimal("0.99"),
            close=close,
            volume=Decimal("1000"),
            volume_unit="shares",
            currency=currency,
            volume_type=VolumeType.TRADED,
            source="portfolio_test_fixture",
            adjustment="unadjusted",
        ))
    return bars


def test_equal_weight_portfolio_uses_only_exact_shared_timestamps():
    datasets = {
        "AAA": make_bars("AAA", [100, 110, 121, 133.1], start_day=0),
        "BBB": make_bars("BBB", [100, 100, 120, 100], start_day=1),
    }

    result = run_portfolio_backtest(
        datasets,
        config=PortfolioConfig(fee_bps=0, slippage_bps=0, periods_per_year=2),
    )

    assert result.instruments == ("AAA", "BBB")
    assert result.weights == {"AAA": 0.5, "BBB": 0.5}
    assert result.common_timestamps == 3
    assert result.observations_by_instrument == {"AAA": 4, "BBB": 4}
    assert result.dropped_observations_by_instrument == {"AAA": 1, "BBB": 1}
    assert result.metrics.periods == 2
    assert result.metrics.total_return == pytest.approx(0.2075)
    assert result.equity_curve[1].period_return == pytest.approx(0.05)
    assert result.equity_curve[2].period_return == pytest.approx(0.15)


def test_explicit_weights_leave_remainder_in_cash():
    datasets = {
        "AAA": make_bars("AAA", [100, 110, 121]),
        "BBB": make_bars("BBB", [100, 90, 81]),
    }
    result = run_portfolio_backtest(
        datasets,
        weights={"AAA": 0.5, "BBB": 0.25},
        config=PortfolioConfig(fee_bps=0, slippage_bps=0),
    )

    assert result.weights == {"AAA": 0.5, "BBB": 0.25}
    assert result.equity_curve[0].gross_exposure == pytest.approx(0.75)
    assert result.equity_curve[0].cash_weight == pytest.approx(0.25)
    assert result.equity_curve[1].period_return == pytest.approx(0.025)
    assert result.equity_curve[2].period_return == pytest.approx(0.025)
    assert result.metrics.average_cash_weight == pytest.approx(0.25)


def test_rebalance_costs_reduce_equity_and_turnover_is_recorded():
    datasets = {
        "AAA": make_bars("AAA", [100, 120, 144]),
        "BBB": make_bars("BBB", [100, 100, 100]),
    }
    gross = run_portfolio_backtest(
        datasets,
        config=PortfolioConfig(fee_bps=0, slippage_bps=0),
    )
    net = run_portfolio_backtest(
        datasets,
        config=PortfolioConfig(fee_bps=10, slippage_bps=10),
    )

    assert net.metrics.total_transaction_cost > 0
    assert net.metrics.total_turnover > 1.0
    assert net.metrics.rebalance_count == 3
    assert net.metrics.total_return < gross.metrics.total_return
    assert net.equity_curve[0].transaction_cost == pytest.approx(20.0)


def test_zero_weights_produce_an_all_cash_baseline():
    datasets = {
        "AAA": make_bars("AAA", [100, 200, 50]),
        "BBB": make_bars("BBB", [100, 50, 200]),
    }
    result = run_portfolio_backtest(
        datasets,
        weights={"AAA": 0.0, "BBB": 0.0},
        config=PortfolioConfig(fee_bps=10, slippage_bps=10),
    )

    assert result.metrics.total_return == pytest.approx(0.0)
    assert result.metrics.annualized_volatility == pytest.approx(0.0)
    assert result.metrics.zero_hurdle_sharpe is None
    assert result.metrics.total_transaction_cost == pytest.approx(0.0)
    assert result.equity_curve[-1].cash_weight == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("weights", "message"),
    [
        ({"AAA": 0.5}, "cover every instrument"),
        ({"AAA": 0.6, "BBB": 0.5}, "sum to 1.0 or less"),
        ({"AAA": -0.1, "BBB": 0.2}, r"in \\[0, 1\\]"),
        ({"AAA": float("nan"), "BBB": 0.2}, r"finite and in \\[0, 1\\]"),
    ],
)
def test_invalid_portfolio_weights_are_rejected(weights, message):
    datasets = {
        "AAA": make_bars("AAA", [100, 101, 102]),
        "BBB": make_bars("BBB", [100, 101, 102]),
    }
    with pytest.raises(ValueError, match=message):
        run_portfolio_backtest(datasets, weights=weights)


def test_portfolio_requires_two_distinct_instruments():
    with pytest.raises(ValueError, match="at least two instruments"):
        run_portfolio_backtest({"AAA": make_bars("AAA", [100, 101, 102])})


def test_dataset_key_must_match_canonical_instrument_id():
    with pytest.raises(ValueError, match="does not match"):
        run_portfolio_backtest({
            "ALIAS": make_bars("AAA", [100, 101, 102]),
            "BBB": make_bars("BBB", [100, 101, 102]),
        })


def test_portfolio_rejects_quote_currency_mismatch():
    with pytest.raises(ValueError, match="same quote currency"):
        run_portfolio_backtest({
            "AAA": make_bars("AAA", [100, 101, 102], currency="USD"),
            "BBB": make_bars("BBB", [100, 101, 102], currency="USDT"),
        })


def test_portfolio_rejects_timeframe_mismatch():
    with pytest.raises(ValueError, match="same bar timeframe"):
        run_portfolio_backtest({
            "AAA": make_bars("AAA", [100, 101, 102], timeframe="1d"),
            "BBB": make_bars("BBB", [100, 101, 102], timeframe="4h"),
        })


def test_portfolio_does_not_forward_fill_missing_timestamps():
    datasets = {
        "AAA": make_bars("AAA", [100, 101, 102], start_day=0),
        "BBB": make_bars("BBB", [100, 101, 102], start_day=10),
    }
    with pytest.raises(ValueError, match="exact shared timestamps"):
        run_portfolio_backtest(datasets)


def test_portfolio_rejects_multiple_venues_inside_one_instrument():
    bars = make_bars("AAA", [100, 101, 102])
    bars[2] = replace(bars[2], venue="OTHER_VENUE")
    with pytest.raises(ValueError, match="one instrument, venue"):
        run_portfolio_backtest({
            "AAA": bars,
            "BBB": make_bars("BBB", [100, 101, 102]),
        })


def test_portfolio_requires_at_least_three_shared_observations():
    datasets = {
        "AAA": make_bars("AAA", [100, 101, 102, 103]),
        "BBB": make_bars("BBB", [100, 101], start_day=1),
    }
    with pytest.raises(ValueError, match="at least three source bars"):
        run_portfolio_backtest(datasets)


def test_portfolio_config_rejects_invalid_cost_and_cash_values():
    with pytest.raises(ValueError, match="initial_cash must be positive"):
        PortfolioConfig(initial_cash=0)
    with pytest.raises(ValueError, match="below 10,000"):
        PortfolioConfig(fee_bps=10_000, slippage_bps=0)
