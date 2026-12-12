"""Leakage-controlled tabular features and next-period labels."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from statistics import pstdev

from atlas_quant.data.validation import validate_bars
from atlas_quant.models import MarketBar

FEATURE_NAMES = (
    "return_1", "return_5", "return_20", "volatility_20",
    "close_vs_sma_5", "close_vs_sma_20", "intraday_range_pct", "close_location",
)


@dataclass(frozen=True, slots=True)
class SupervisedSample:
    """One point-in-time feature row and its future label."""

    timestamp: datetime
    label_end_timestamp: datetime
    features: dict[str, float]
    target: int
    forward_return: float


def build_supervised_samples(
    bars: Sequence[MarketBar], *, lookback: int = 20, horizon: int = 1
) -> list[SupervisedSample]:
    """Build features from bars through t and label return from t to t+h.

    Feature calculation never reads bars after t. The future label is stored
    separately with its ending timestamp for chronological boundary purging.
    """
    if lookback < 20:
        raise ValueError("lookback must be at least 20 bars for the fixed feature set")
    if horizon < 1:
        raise ValueError("horizon must be at least one bar")
    if len(bars) < lookback + horizon + 1:
        raise ValueError("not enough bars for the requested lookback and horizon")

    report = validate_bars(list(bars))
    if not report.is_valid:
        codes = ", ".join(sorted({issue.code for issue in report.issues}))
        raise ValueError(f"market data failed validation: {codes}")

    first = bars[0]
    closes: list[float] = []
    previous_timestamp: datetime | None = None
    for bar in bars:
        if (
            bar.instrument_id, bar.venue, bar.timeframe, bar.currency
        ) != (first.instrument_id, first.venue, first.timeframe, first.currency):
            raise ValueError("feature input must contain one instrument, venue, timeframe and currency")
        if previous_timestamp is not None and bar.timestamp <= previous_timestamp:
            raise ValueError("bars must be strictly increasing by timestamp")
        previous_timestamp = bar.timestamp
        close = float(bar.close)
        if not isfinite(close) or close <= 0:
            raise ValueError("close prices must be finite and positive")
        closes.append(close)

    samples: list[SupervisedSample] = []
    for index in range(lookback, len(bars) - horizon):
        current_close = closes[index]
        returns = [
            closes[position] / closes[position - 1] - 1.0
            for position in range(index - lookback + 1, index + 1)
        ]
        sma_5 = sum(closes[index - 4 : index + 1]) / 5
        sma_20 = sum(closes[index - 19 : index + 1]) / 20
        bar = bars[index]
        intraday_range = float(bar.high - bar.low)
        close_location = float(bar.close - bar.low) / intraday_range if intraday_range > 0 else 0.5
        features = {
            "return_1": current_close / closes[index - 1] - 1.0,
            "return_5": current_close / closes[index - 5] - 1.0,
            "return_20": current_close / closes[index - 20] - 1.0,
            "volatility_20": pstdev(returns),
            "close_vs_sma_5": current_close / sma_5 - 1.0,
            "close_vs_sma_20": current_close / sma_20 - 1.0,
            "intraday_range_pct": intraday_range / current_close,
            "close_location": close_location,
        }
        if not all(isfinite(value) for value in features.values()):
            raise ValueError("feature generation produced a non-finite value")

        future_close = closes[index + horizon]
        forward_return = future_close / current_close - 1.0
        samples.append(SupervisedSample(
            timestamp=bar.timestamp,
            label_end_timestamp=bars[index + horizon].timestamp,
            features=features,
            target=1 if forward_return > 0 else 0,
            forward_return=forward_return,
        ))
    if not samples:
        raise ValueError("feature generation produced no samples")
    return samples
