"""Data-quality checks independent of trading strategies."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from atlas_quant.models import DatasetIssue, MarketBar, ValidationReport


def validate_bars(bars: list[MarketBar]) -> ValidationReport:
    """Validate OHLCV values, per-series ordering, and duplicate bar identities."""
    issues: list[DatasetIssue] = []
    if not bars:
        return ValidationReport(
            0, 0, (DatasetIssue("empty_dataset", "Dataset contains no bars"),)
        )

    seen: set[tuple[str, str, str, str]] = set()
    latest_by_series: dict[tuple[str, str, str], datetime] = {}

    for row_number, bar in enumerate(bars, start=1):
        stamp = bar.timestamp.astimezone(UTC)
        series = (bar.instrument_id, bar.venue, bar.timeframe)
        identity = (*series, stamp.isoformat())

        if identity in seen:
            issues.append(DatasetIssue(
                "duplicate_bar",
                "Duplicate instrument/venue/timeframe timestamp",
                row_number,
            ))
        else:
            seen.add(identity)

        previous_stamp = latest_by_series.get(series)
        if previous_stamp is not None and stamp < previous_stamp:
            issues.append(DatasetIssue(
                "out_of_order_bar",
                "Bar timestamp is earlier than the previous bar in this series",
                row_number,
            ))
        if previous_stamp is None or stamp > previous_stamp:
            latest_by_series[series] = stamp

        prices = (bar.open, bar.high, bar.low, bar.close)
        if not all(value.is_finite() for value in prices):
            issues.append(DatasetIssue(
                "non_finite_price",
                "OHLC prices must all be finite decimal values",
                row_number,
            ))
        else:
            if any(value <= Decimal("0") for value in prices):
                issues.append(DatasetIssue(
                    "non_positive_price",
                    "OHLC prices must all be greater than zero",
                    row_number,
                ))
            if bar.low > min(bar.open, bar.close):
                issues.append(DatasetIssue(
                    "invalid_low",
                    "Low exceeds open or close",
                    row_number,
                ))
            if bar.high < max(bar.open, bar.close):
                issues.append(DatasetIssue(
                    "invalid_high",
                    "High is below open or close",
                    row_number,
                ))
            if bar.high < bar.low:
                issues.append(DatasetIssue(
                    "invalid_range",
                    "High is below low",
                    row_number,
                ))

        if not bar.volume.is_finite():
            issues.append(DatasetIssue(
                "non_finite_volume",
                "Volume must be a finite decimal value",
                row_number,
            ))
        elif bar.volume < Decimal("0"):
            issues.append(DatasetIssue(
                "negative_volume",
                "Volume cannot be negative",
                row_number,
            ))

    invalid_rows = {
        issue.row_number for issue in issues if issue.row_number is not None
    }
    return ValidationReport(
        len(bars),
        len(bars) - len(invalid_rows),
        tuple(issues),
    )
