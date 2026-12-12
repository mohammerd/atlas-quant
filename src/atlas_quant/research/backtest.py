"""Single-instrument long-only backtester with delayed, next-bar execution.

Signals are computed at each bar close from history available at that close.
A signal is applied at the next bar close; it cannot earn the return that
occurred before it was formed. Fees and slippage are charged on traded weight.
This is a conservative research simulation, not a broker fill simulator.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite, sqrt
from statistics import mean, stdev
from collections.abc import Sequence

from atlas_quant.data.validation import validate_bars
from atlas_quant.models import MarketBar
from atlas_quant.research.strategies import LongOnlyStrategy


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    initial_cash: float = 10_000.0
    fee_bps: float = 5.0
    slippage_bps: float = 5.0
    periods_per_year: int = 252
    initial_position: float = 0.0

    def __post_init__(self) -> None:
        numeric_values = (self.initial_cash, self.fee_bps, self.slippage_bps)
        if not all(isfinite(value) for value in numeric_values):
            raise ValueError("initial_cash, fee_bps and slippage_bps must be finite")
        if self.initial_cash <= 0:
            raise ValueError("initial_cash must be positive")
        if self.fee_bps < 0 or self.slippage_bps < 0:
            raise ValueError("fees and slippage cannot be negative")
        if self.fee_bps + self.slippage_bps >= 10_000:
            raise ValueError("combined fees and slippage must be below 10,000 basis points")
        if self.periods_per_year <= 0:
            raise ValueError("periods_per_year must be positive")
        if not isfinite(self.initial_position) or not 0.0 <= self.initial_position <= 1.0:
            raise ValueError("initial_position must be finite and between 0 and 1")


@dataclass(frozen=True, slots=True)
class EquityPoint:
    timestamp: str
    equity: float
    period_return: float
    position_at_close: float
    traded_weight: float
    transaction_cost: float


@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    total_return: float
    annualized_return: float
    annualized_volatility: float
    zero_hurdle_sharpe: float | None
    max_drawdown: float
    total_turnover: float
    average_exposure: float
    rebalance_count: int
    total_transaction_cost: float
    periods: int


@dataclass(frozen=True, slots=True)
class BacktestResult:
    strategy_name: str
    instrument_id: str
    currency: str
    equity_curve: tuple[EquityPoint, ...]
    metrics: PerformanceMetrics
    execution_model: str = "signal_at_close_filled_next_close"


def _validate_input(bars: Sequence[MarketBar]) -> None:
    if len(bars) < 3:
        raise ValueError("at least three bars are required for a meaningful backtest")
    for bar in bars:
        prices = (bar.open, bar.high, bar.low, bar.close)
        if any(not value.is_finite() or value <= 0 for value in prices):
            raise ValueError("all OHLC prices must be finite and positive")
        if not bar.volume.is_finite() or bar.volume < 0:
            raise ValueError("volume must be finite and non-negative")
    report = validate_bars(list(bars))
    if not report.is_valid:
        codes = ", ".join(sorted({issue.code for issue in report.issues}))
        raise ValueError(f"market data failed validation: {codes}")
    first = bars[0]
    for index, bar in enumerate(bars):
        if (bar.instrument_id, bar.venue, bar.timeframe, bar.currency) != (
            first.instrument_id, first.venue, first.timeframe, first.currency
        ):
            raise ValueError("backtest input must contain one instrument, venue, timeframe and currency")
        if index and bar.timestamp <= bars[index - 1].timestamp:
            raise ValueError("bars must be strictly increasing by timestamp")


def _metrics(
    equity_curve: Sequence[EquityPoint],
    config: BacktestConfig,
) -> PerformanceMetrics:
    if len(equity_curve) < 2:
        raise ValueError("equity curve must contain at least two points")
    equities = [point.equity for point in equity_curve]
    returns = [point.period_return for point in equity_curve[1:]]
    periods = len(returns)
    if any(not isfinite(value) or value <= 0 for value in equities):
        raise ValueError("equity curve contains invalid equity values")

    total_return = equities[-1] / config.initial_cash - 1.0
    annualized_return = (equities[-1] / config.initial_cash) ** (config.periods_per_year / periods) - 1.0
    daily_volatility = stdev(returns) if len(returns) > 1 else 0.0
    volatility = daily_volatility * sqrt(config.periods_per_year)
    # This zero-hurdle ratio is not an interest rate or risk-free return assumption.
    zero_hurdle_sharpe = None
    if len(returns) > 1 and daily_volatility > 0:
        zero_hurdle_sharpe = mean(returns) / daily_volatility * sqrt(config.periods_per_year)

    peak = config.initial_cash
    max_drawdown = 0.0
    for equity in equities:
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)

    return PerformanceMetrics(
        total_return=total_return,
        annualized_return=annualized_return,
        annualized_volatility=volatility,
        zero_hurdle_sharpe=zero_hurdle_sharpe,
        max_drawdown=max_drawdown,
        total_turnover=sum(point.traded_weight for point in equity_curve),
        average_exposure=sum(point.position_at_close for point in equity_curve) / len(equity_curve),
        rebalance_count=sum(point.traded_weight > 0 for point in equity_curve),
        total_transaction_cost=sum(point.transaction_cost for point in equity_curve),
        periods=periods,
    )


def run_backtest(
    bars: Sequence[MarketBar],
    strategy: LongOnlyStrategy,
    config: BacktestConfig = BacktestConfig(),
) -> BacktestResult:
    """Run a one-instrument long/cash simulation with one-bar signal delay.

    At bar i close, the target signal computed using bar i-1 history is applied.
    The close[i-1] -> close[i] market return is earned using the position held
    after close[i-1]. Transaction costs are charged when the position changes.
    """
    _validate_input(bars)
    signals: list[float] = []
    for index in range(len(bars)):
        # Pass only the historical prefix; future bars are inaccessible to strategy.
        target = float(strategy.target_weight(bars[: index + 1]))
        if not isfinite(target) or not 0.0 <= target <= 1.0:
            raise ValueError("strategy target weight must be finite and between 0 and 1")
        signals.append(target)

    first = bars[0]
    cost_rate = (config.fee_bps + config.slippage_bps) / 10_000.0
    held_position = config.initial_position
    initial_traded_weight = abs(held_position)
    initial_transaction_cost = config.initial_cash * initial_traded_weight * cost_rate
    equity = config.initial_cash - initial_transaction_cost
    total_cost = initial_transaction_cost
    curve: list[EquityPoint] = [
        EquityPoint(
            timestamp=first.timestamp.isoformat(),
            equity=equity,
            period_return=equity / config.initial_cash - 1.0,
            position_at_close=held_position,
            traded_weight=initial_traded_weight,
            transaction_cost=initial_transaction_cost,
        )
    ]

    for index in range(1, len(bars)):
        previous_equity = equity
        previous_close = float(bars[index - 1].close)
        current_close = float(bars[index].close)
        market_return = current_close / previous_close - 1.0
        equity *= 1.0 + held_position * market_return

        # The signal formed at previous close becomes active only at current close.
        new_position = signals[index - 1]
        traded_weight = abs(new_position - held_position)
        transaction_cost = equity * traded_weight * cost_rate
        equity -= transaction_cost
        total_cost += transaction_cost
        held_position = new_position

        if not isfinite(equity) or equity <= 0:
            raise ValueError("portfolio equity became non-positive; backtest stopped")
        curve.append(
            EquityPoint(
                timestamp=bars[index].timestamp.isoformat(),
                equity=equity,
                period_return=equity / previous_equity - 1.0,
                position_at_close=held_position,
                traded_weight=traded_weight,
                transaction_cost=transaction_cost,
            )
        )

    metrics = _metrics(curve, config)
    if abs(metrics.total_transaction_cost - total_cost) > 1e-7:
        raise AssertionError("transaction-cost accounting invariant failed")
    return BacktestResult(
        strategy_name=strategy.name,
        instrument_id=first.instrument_id,
        currency=first.currency,
        equity_curve=tuple(curve),
        metrics=metrics,
    )
