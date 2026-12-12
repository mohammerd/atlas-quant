"""Data-quality checks independent of trading strategies."""
from __future__ import annotations
from datetime import timezone
from decimal import Decimal
from atlas_quant.models import DatasetIssue, MarketBar, ValidationReport

def validate_bars(bars: list[MarketBar]) -> ValidationReport:
    issues: list[DatasetIssue] = []
    if not bars:
        return ValidationReport(0, 0, (DatasetIssue("empty_dataset", "Dataset contains no bars"),))
    seen: set[tuple[str, str, str, str]] = set()
    for row_number, bar in enumerate(bars, start=1):
        stamp = bar.timestamp.astimezone(timezone.utc)
        identity = (bar.instrument_id, bar.venue, bar.timeframe, stamp.isoformat())
        if identity in seen:
            issues.append(DatasetIssue("duplicate_bar", "Duplicate instrument/venue/timeframe timestamp", row_number))
        else:
            seen.add(identity)
        if bar.low > min(bar.open, bar.close):
            issues.append(DatasetIssue("invalid_low", "Low exceeds open or close", row_number))
        if bar.high < max(bar.open, bar.close):
            issues.append(DatasetIssue("invalid_high", "High is below open or close", row_number))
        if bar.high < bar.low:
            issues.append(DatasetIssue("invalid_range", "High is below low", row_number))
        if bar.volume < Decimal("0"):
            issues.append(DatasetIssue("negative_volume", "Volume cannot be negative", row_number))
    invalid = {issue.row_number for issue in issues if issue.row_number is not None}
    return ValidationReport(len(bars), len(bars) - len(invalid), tuple(issues))
