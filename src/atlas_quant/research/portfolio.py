"""Long-only, synchronized multi-instrument portfolio research.

This engine is deliberately separate from the single-instrument strategy
backtester. It applies a predeclared target allocation at each shared close,
marks existing holdings to the next shared close, and estimates trading costs
on the rebalance turnover. It does not model FX conversion, distributions,
taxes, market impact, or executable fills.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite, sqrt
from statistics import mean, stdev

from atlas_quant.data.validation import validate_bars
from atlas_quant.models import MarketBar


@dataclass(frozen=True, slots=True)
class PortfolioConfig:
    initial_cash: float = 10_000.0
    fee_bps: float = 5.0
    slippage_bps: float = 5.0
    periods_per_year: int = 252

    def __post_init__(self) -> None:
        numeric = (self.initial_cash, self.fee_bps, self.slippage_bps)
        if not all(isfinite(value) for value in numeric):
            raise ValueError("initial_cash, fee_bps and slippage_bps must be finite")
        if self.initial_cash <= 0:
            raise ValueError("initial_cash must be positive")
        if self.fee_bps < 0 or self.slippage_bps < 0:
            raise ValueError("fees and slippage cannot be negative")
        if self.fee_bps + self.slippage_bps >= 10_000:
            raise ValueError("combined fees and slippage must be below 10,000 basis points")
        if self.periods_per_year <= 0:
            raise ValueError("periods_per_year must be positive")


@dataclass(frozen=True, slots=True)
class PortfolioEquityPoint:
    timestamp: str
    equity: float
    period_return: float
    gross_exposure: float
    cash_weight: float
    turnover: float
    transaction_cost: float
    asset_returns: dict[str, float]


@dataclass(frozen=True, slots=True)
class PortfolioPerformanceMetrics:
    total_return: float
    annualized_return: float
    annualized_volatility: float
    zero_hurdle_sharpe: float | None
    max_drawdown: float
    total_turnover: float
    average_gross_exposure: float
    average_cash_weight: float
    rebalance_count: int
    total_transaction_cost: float
    periods: int


@dataclass(frozen=True, slots=True)
class PortfolioBacktestResult:
    instruments: tuple[str, ...]
    currency: str
    timeframe: str
    weights: dict[str, float]
    common_timestamps: int
    start_timestamp: str
    end_timestamp: str
    observations_by_instrument: dict[str, int]
    dropped_observations_by_instrument: dict[str, int]
    equity_curve: tuple[PortfolioEquityPoint, ...]
    metrics: PortfolioPerformanceMetrics
    execution_model: str = "close_to_close_returns_with_close_rebalance"


def _validated_series(
    datasets: Mapping[str, Sequence[MarketBar]],
) -> tuple[dict[str, dict[datetime, MarketBar]], str, str]:
    if len(datasets) < 2:
        raise ValueError("portfolio research requires at least two instruments")

    indexed: dict[str, dict[datetime, MarketBar]] = {}
    portfolio_currency: str | None = None
    portfolio_timeframe: str | None = None

    for instrument_id, source_bars in sorted(datasets.items()):
        if not isinstance(instrument_id, str) or not instrument_id.strip():
            raise ValueError("instrument identifiers must be non-empty strings")
        bars = list(source_bars)
        if len(bars) < 3:
            raise ValueError(f"{instrument_id}: at least three source bars are required")
        report = validate_bars(bars)
        if not report.is_valid:
            codes = ", ".join(sorted({issue.code for issue in report.issues}))
            raise ValueError(f"{instrument_id}: market data failed validation: {codes}")

        first = bars[0]
        if first.instrument_id != instrument_id:
            raise ValueError(
                f"dataset key {instrument_id!r} does not match "
                f"bar instrument_id {first.instrument_id!r}"
            )
        series_venue = first.venue
        series_timeframe = first.timeframe
        series_currency = first.currency
        for bar in bars:
            if (
                bar.instrument_id != instrument_id
                or bar.venue != series_venue
                or bar.timeframe != series_timeframe
                or bar.currency != series_currency
            ):
                raise ValueError(
                    f"{instrument_id}: each input must contain one instrument, "
                    "venue, timeframe and currency"
                )

        if portfolio_currency is None:
            portfolio_currency = series_currency
            portfolio_timeframe = series_timeframe
        elif series_currency != portfolio_currency:
            raise ValueError(
                "all instruments must use the same quote currency; "
                "Atlas does not perform currency conversion"
            )
        elif series_timeframe != portfolio_timeframe:
            raise ValueError("all instruments must use the same bar timeframe")

        timestamp_index: dict[datetime, MarketBar] = {}
        previous_timestamp: datetime | None = None
        for bar in bars:
            timestamp = bar.timestamp.astimezone(UTC)
            if previous_timestamp is not None and timestamp <= previous_timestamp:
                raise ValueError(f"{instrument_id}: bars must be strictly increasing")
            close = float(bar.close)
            if not isfinite(close) or close <= 0:
                raise ValueError(f"{instrument_id}: close price must be finite and positive")
            timestamp_index[timestamp] = bar
            previous_timestamp = timestamp
        indexed[instrument_id] = timestamp_index

    assert portfolio_currency is not None
    assert portfolio_timeframe is not None
    return indexed, portfolio_currency, portfolio_timeframe


def _target_weights(
    instrument_ids: tuple[str, ...],
    weights: Mapping[str, float] | None,
) -> dict[str, float]:
    if weights is None:
        equal_weight = 1.0 / len(instrument_ids)
        return {instrument_id: equal_weight for instrument_id in instrument_ids}

    if set(weights) != set(instrument_ids):
        missing = sorted(set(instrument_ids) - set(weights))
        unexpected = sorted(set(weights) - set(instrument_ids))
        raise ValueError(
            f"weights must cover every instrument exactly; missing={missing}, "
            f"unexpected={unexpected}"
        )

    target: dict[str, float] = {}
    for instrument_id in instrument_ids:
        raw_weight = weights[instrument_id]
        if isinstance(raw_weight, bool):
            raise ValueError(f"weight for {instrument_id} must be numeric")
        try:
            weight = float(raw_weight)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"weight for {instrument_id} must be numeric") from exc
        if not isfinite(weight) or not 0.0 <= weight <= 1.0:
            raise ValueError(f"weight for {instrument_id} must be finite and in [0, 1]")
        target[instrument_id] = weight

    if sum(target.values()) > 1.0:
        raise ValueError("long-only portfolio weights must sum to 1.0 or less")
    return target


def _performance_metrics(
    equity_curve: Sequence[PortfolioEquityPoint],
    config: PortfolioConfig,
) -> PortfolioPerformanceMetrics:
    if len(equity_curve) < 3:
        raise ValueError("portfolio equity curve requires at least three shared timestamps")

    equities = [point.equity for point in equity_curve]
    returns = [point.period_return for point in equity_curve[1:]]
    if any(not isfinite(value) or value <= 0 for value in equities):
        raise ValueError("portfolio equity contains a non-finite or non-positive value")
    if any(not isfinite(value) for value in returns):
        raise ValueError("portfolio returns contain a non-finite value")

    periods = len(returns)
    total_return = equities[-1] / config.initial_cash - 1.0
    annualized_return = (
        (equities[-1] / config.initial_cash) ** (config.periods_per_year / periods) - 1.0
    )
    period_volatility = stdev(returns) if len(returns) > 1 else 0.0
    annualized_volatility = period_volatility * sqrt(config.periods_per_year)
    sharpe = None
    if len(returns) > 1 and period_volatility > 0:
        sharpe = mean(returns) / period_volatility * sqrt(config.periods_per_year)

    peak = config.initial_cash
    max_drawdown = 0.0
    for equity in equities:
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, (peak - equity) / peak)

    return PortfolioPerformanceMetrics(
        total_return=total_return,
        annualized_return=annualized_return,
        annualized_volatility=annualized_volatility,
        zero_hurdle_sharpe=sharpe,
        max_drawdown=max_drawdown,
        total_turnover=sum(point.turnover for point in equity_curve),
        average_gross_exposure=mean(point.gross_exposure for point in equity_curve),
        average_cash_weight=mean(point.cash_weight for point in equity_curve),
        rebalance_count=sum(point.turnover > 0.0 for point in equity_curve),
        total_transaction_cost=sum(point.transaction_cost for point in equity_curve),
        periods=periods,
    )


def run_portfolio_backtest(
    datasets: Mapping[str, Sequence[MarketBar]],
    *,
    weights: Mapping[str, float] | None = None,
    config: PortfolioConfig = PortfolioConfig(),
) -> PortfolioBacktestResult:
    """Backtest a fixed long-only target allocation across exact shared closes.

    Inputs are intersected by UTC timestamp. Missing observations are never
    forward-filled. The portfolio is marked to market from close to close,
    then rebalanced to its predeclared target weights at each shared close.
    Residual capital remains in zero-yield cash. Costs are charged on the
    gross absolute change in risky-asset weights at each rebalance.
    """
    indexed, currency, timeframe = _validated_series(datasets)
    instrument_ids = tuple(sorted(indexed))
    target_weights = _target_weights(instrument_ids, weights)

    common_timestamps = set.intersection(
        *(set(timestamp_index) for timestamp_index in indexed.values())
    )
    timestamps = sorted(common_timestamps)
    if len(timestamps) < 3:
        raise ValueError(
            "at least three exact shared timestamps are required; "
            "missing bars are not forward-filled"
        )

    observations = {key: len(value) for key, value in indexed.items()}
    dropped = {
        key: observations[key] - len(timestamps)
        for key in instrument_ids
    }
    cost_rate = (config.fee_bps + config.slippage_bps) / 10_000.0
    held_weights = {instrument_id: 0.0 for instrument_id in instrument_ids}
    gross_exposure = sum(target_weights.values())
    cash_weight = 1.0 - gross_exposure

    initial_turnover = sum(abs(target_weights[key]) for key in instrument_ids)
    initial_cost = config.initial_cash * initial_turnover * cost_rate
    equity = config.initial_cash - initial_cost
    if not isfinite(equity) or equity <= 0:
        raise ValueError("initial portfolio transaction costs consume all capital")

    curve: list[PortfolioEquityPoint] = [
        PortfolioEquityPoint(
            timestamp=timestamps[0].isoformat(),
            equity=equity,
            period_return=equity / config.initial_cash - 1.0,
            gross_exposure=gross_exposure,
            cash_weight=cash_weight,
            turnover=initial_turnover,
            transaction_cost=initial_cost,
            asset_returns={},
        )
    ]
    held_weights = dict(target_weights)

    for previous_timestamp, timestamp in zip(timestamps, timestamps[1:], strict=False):
        asset_returns: dict[str, float] = {}
        portfolio_return = 0.0
        for instrument_id in instrument_ids:
            previous_close = float(indexed[instrument_id][previous_timestamp].close)
            current_close = float(indexed[instrument_id][timestamp].close)
            asset_return = current_close / previous_close - 1.0
            asset_returns[instrument_id] = asset_return
            portfolio_return += held_weights[instrument_id] * asset_return

        previous_equity = equity
        pretrade_equity = equity * (1.0 + portfolio_return)
        if not isfinite(pretrade_equity) or pretrade_equity <= 0:
            raise ValueError("portfolio equity became non-positive; backtest stopped")

        denominator = 1.0 + portfolio_return
        drifted_weights = {
            instrument_id: held_weights[instrument_id]
            * (1.0 + asset_returns[instrument_id])
            / denominator
            for instrument_id in instrument_ids
        }
        turnover = sum(
            abs(target_weights[instrument_id] - drifted_weights[instrument_id])
            for instrument_id in instrument_ids
        )
        transaction_cost = pretrade_equity * turnover * cost_rate
        equity = pretrade_equity - transaction_cost
        if not isfinite(equity) or equity <= 0:
            raise ValueError("portfolio equity became non-positive after transaction costs")

        held_weights = dict(target_weights)
        curve.append(
            PortfolioEquityPoint(
                timestamp=timestamp.isoformat(),
                equity=equity,
                period_return=equity / previous_equity - 1.0,
                gross_exposure=gross_exposure,
                cash_weight=cash_weight,
                turnover=turnover,
                transaction_cost=transaction_cost,
                asset_returns=asset_returns,
            )
        )

    metrics = _performance_metrics(curve, config)
    return PortfolioBacktestResult(
        instruments=instrument_ids,
        currency=currency,
        timeframe=timeframe,
        weights=target_weights,
        common_timestamps=len(timestamps),
        start_timestamp=timestamps[0].isoformat(),
        end_timestamp=timestamps[-1].isoformat(),
        observations_by_instrument=observations,
        dropped_observations_by_instrument=dropped,
        equity_curve=tuple(curve),
        metrics=metrics,
    )
