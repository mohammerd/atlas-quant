"""Technical completeness checks for date-bounded Binance Spot history.

This evaluator checks the exact fixed-interval candle sequence requested in a
Binance history manifest. It does not authenticate the provider, verify data
rights, establish instrument suitability, or authorize a paper/live trade.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import re

from atlas_quant.data.dataset_manifest import DatasetManifest
from atlas_quant.data.validation import validate_bars
from atlas_quant.models import AssetClass, MarketBar


_INTERVAL_PATTERN = re.compile(r"^([1-9][0-9]*)(s|m|h|d)$")
_MAX_EXPECTED_BARS = 5_000_000
_PREVIEW_LIMIT = 20


@dataclass(frozen=True, slots=True)
class BinanceSpotHistoryQualityReport:
    """Technical completeness report for one exact Binance Spot CSV snapshot."""

    technically_complete: bool
    blocking_reasons: tuple[str, ...]
    warnings: tuple[str, ...]
    instrument_id: str
    timeframe: str
    requested_start: str | None
    requested_end_exclusive: str | None
    expected_bar_count: int
    actual_bar_count: int
    missing_bar_count: int
    missing_timestamps_preview: tuple[str, ...]
    unexpected_bar_count: int
    unexpected_timestamps_preview: tuple[str, ...]
    first_bar_timestamp: str | None
    last_bar_timestamp: str | None
    last_bar_complete: bool
    dataset_sha256: str
    data_rights_status: str
    validation_issue_codes: tuple[str, ...]
    scope: str = "technical data integrity and bar coverage only"


def _utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _parse_timestamp(value: object, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"manifest request parameter {field_name} is required")
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(
            f"manifest request parameter {field_name} must be an ISO-8601 timestamp"
        ) from exc
    return _utc(parsed, field_name)


def _interval_delta(interval: str) -> timedelta:
    match = _INTERVAL_PATTERN.fullmatch(interval)
    if match is None:
        raise ValueError(
            "supported completeness intervals are fixed Binance intervals "
            "(for example 1m, 1h, 1d); weekly and calendar-month intervals are not supported"
        )
    count = int(match.group(1))
    unit = match.group(2)
    seconds_per_unit = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    return timedelta(seconds=count * seconds_per_unit)


def _epoch_microseconds(value: datetime) -> int:
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    delta = value - epoch
    return (
        (delta.days * 86_400 + delta.seconds) * 1_000_000
        + delta.microseconds
    )


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def evaluate_binance_spot_history(
    bars: Sequence[MarketBar],
    manifest: DatasetManifest,
    *,
    as_of: datetime,
) -> BinanceSpotHistoryQualityReport:
    """Check canonical bars against the exact range recorded by the downloader.

    The requested range is taken from the verified manifest's `start` and
    `end_exclusive` request parameters. Fixed intervals must begin and end on
    interval boundaries. A final candle is complete only when its interval has
    elapsed by `as_of`.
    """
    if not isinstance(manifest, DatasetManifest):
        raise TypeError("manifest must be a DatasetManifest")
    instant = _utc(as_of, "as_of")
    materialized = list(bars)
    blockers: list[str] = []
    warnings: list[str] = []
    issue_codes: tuple[str, ...] = ()

    if not materialized:
        blockers.append("empty_dataset")
    else:
        validation = validate_bars(materialized)
        issue_codes = tuple(sorted({issue.code for issue in validation.issues}))
        if not validation.is_valid:
            blockers.append("canonical_validation_failed")

    if manifest.provider != "Binance Spot public market-data API":
        blockers.append("provider_not_binance_spot_history")
    if manifest.venue != "BINANCE_SPOT":
        blockers.append("venue_not_binance_spot")
    if manifest.asset_class != AssetClass.CRYPTO.value:
        blockers.append("asset_class_not_crypto")

    parameters = manifest.request_parameters
    symbol = parameters.get("symbol")
    interval = parameters.get("interval")
    start: datetime | None = None
    end: datetime | None = None
    delta: timedelta | None = None

    if not isinstance(symbol, str) or not symbol.strip():
        blockers.append("request_symbol_missing")
    if not isinstance(interval, str) or not interval.strip():
        blockers.append("request_interval_missing")
        interval = manifest.timeframe
    if interval != manifest.timeframe:
        blockers.append("request_interval_mismatch")

    try:
        start = _parse_timestamp(parameters.get("start"), "start")
        end = _parse_timestamp(parameters.get("end_exclusive"), "end_exclusive")
        if start >= end:
            blockers.append("invalid_requested_range")
    except (TypeError, ValueError):
        blockers.append("invalid_requested_range")

    if start is not None and end is not None and start < end:
        try:
            delta = _interval_delta(str(interval))
        except ValueError:
            blockers.append("unsupported_interval")

    expected: list[datetime] = []
    expected_count = 0
    if start is not None and end is not None and delta is not None:
        step_us = _epoch_microseconds(datetime(1970, 1, 1, tzinfo=UTC) + delta)
        start_us = _epoch_microseconds(start)
        end_us = _epoch_microseconds(end)
        span_us = end_us - start_us
        if start_us % step_us != 0 or end_us % step_us != 0 or span_us % step_us != 0:
            blockers.append("requested_range_not_interval_aligned")
        else:
            expected_count = span_us // step_us
            if expected_count > _MAX_EXPECTED_BARS:
                blockers.append("requested_range_exceeds_quality_check_limit")
                expected_count = 0
            else:
                expected = [
                    start + (delta * index)
                    for index in range(expected_count)
                ]

        if end > instant:
            blockers.append("requested_end_is_in_the_future")

    # Check that the manifest and bars describe one exact Binance Spot series.
    series_fields = {
        "instrument_id": {bar.instrument_id for bar in materialized},
        "venue": {bar.venue for bar in materialized},
        "timeframe": {bar.timeframe for bar in materialized},
        "currency": {bar.currency for bar in materialized},
        "source": {bar.source for bar in materialized},
    }
    if any(len(values) != 1 for values in series_fields.values()):
        blockers.append("mixed_market_data_series")
    if materialized:
        if series_fields["instrument_id"] != {manifest.instrument_id}:
            blockers.append("manifest_instrument_mismatch")
        if series_fields["venue"] != {manifest.venue}:
            blockers.append("manifest_venue_mismatch")
        if series_fields["timeframe"] != {manifest.timeframe}:
            blockers.append("manifest_timeframe_mismatch")
        if series_fields["currency"] != {manifest.currency}:
            blockers.append("manifest_currency_mismatch")
        if series_fields["source"] != {manifest.source}:
            blockers.append("manifest_source_mismatch")
        if any(bar.asset_class is not AssetClass.CRYPTO for bar in materialized):
            blockers.append("non_crypto_bar_present")

    if symbol and materialized:
        quote = manifest.currency
        if not symbol.endswith(quote) or len(symbol) <= len(quote):
            blockers.append("request_symbol_quote_mismatch")
        else:
            expected_instrument = f"{symbol[:-len(quote)]}/{quote}"
            if manifest.instrument_id != expected_instrument:
                blockers.append("request_symbol_instrument_mismatch")

    if len(materialized) != manifest.row_count:
        blockers.append("manifest_row_count_mismatch")

    timestamps = [bar.timestamp.astimezone(UTC) for bar in materialized]
    timestamp_set = set(timestamps)
    expected_set = set(expected)
    missing = sorted(expected_set - timestamp_set)
    unexpected = sorted(timestamp_set - expected_set) if expected else timestamps

    if missing:
        blockers.append("missing_candles")
    if unexpected:
        blockers.append("unexpected_candles")

    last_bar_complete = False
    if timestamps and delta is not None:
        last_timestamp = max(timestamps)
        last_bar_complete = last_timestamp + delta <= instant
        if not last_bar_complete:
            blockers.append("latest_candle_incomplete")

    if manifest.data_rights_status.casefold() == "unverified":
        warnings.append("data_rights_unverified")
    if manifest.retrieved_at is None:
        warnings.append("manifest_retrieval_time_missing")

    first_timestamp = min(timestamps) if timestamps else None
    last_timestamp = max(timestamps) if timestamps else None
    unique_blockers = tuple(dict.fromkeys(blockers))
    return BinanceSpotHistoryQualityReport(
        technically_complete=not unique_blockers,
        blocking_reasons=unique_blockers,
        warnings=tuple(warnings),
        instrument_id=manifest.instrument_id,
        timeframe=manifest.timeframe,
        requested_start=_iso(start),
        requested_end_exclusive=_iso(end),
        expected_bar_count=expected_count,
        actual_bar_count=len(materialized),
        missing_bar_count=len(missing),
        missing_timestamps_preview=tuple(_iso(value) or "" for value in missing[:_PREVIEW_LIMIT]),
        unexpected_bar_count=len(unexpected),
        unexpected_timestamps_preview=tuple(
            _iso(value) or "" for value in sorted(unexpected)[:_PREVIEW_LIMIT]
        ),
        first_bar_timestamp=_iso(first_timestamp),
        last_bar_timestamp=_iso(last_timestamp),
        last_bar_complete=last_bar_complete,
        dataset_sha256=manifest.sha256,
        data_rights_status=manifest.data_rights_status,
        validation_issue_codes=issue_codes,
    )
