from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.data.validation import validate_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def bar(**overrides):
    values = dict(
        instrument_id="TEST",
        asset_class=AssetClass.EQUITY,
        venue="TEST",
        timestamp=datetime(2026, 1, 5, tzinfo=UTC),
        timeframe="1d",
        open=Decimal("10"),
        high=Decimal("12"),
        low=Decimal("9"),
        close=Decimal("11"),
        volume=Decimal("100"),
        volume_unit="shares",
        currency="USD",
        volume_type=VolumeType.TRADED,
        source="test",
        adjustment="unadjusted",
    )
    values.update(overrides)
    return MarketBar(**values)


def test_valid_bar_passes():
    report = validate_bars([bar()])
    assert report.is_valid and report.total_rows == 1


def test_duplicate_timestamp_detected():
    result = validate_bars([bar(), bar()])
    assert not result.is_valid
    assert any(issue.code == "duplicate_bar" for issue in result.issues)


def test_invalid_high_detected():
    result = validate_bars([bar(high=Decimal("10.5"))])
    assert any(issue.code == "invalid_high" for issue in result.issues)


def test_negative_volume_detected():
    result = validate_bars([bar(volume=Decimal("-1"))])
    assert any(issue.code == "negative_volume" for issue in result.issues)


def test_empty_dataset_rejected():
    assert validate_bars([]).issues[0].code == "empty_dataset"


def test_non_finite_ohlc_is_reported_without_decimal_comparison_error():
    result = validate_bars([bar(close=Decimal("NaN"))])
    assert any(issue.code == "non_finite_price" for issue in result.issues)
    assert result.valid_rows == 0


def test_non_finite_volume_is_reported():
    result = validate_bars([bar(volume=Decimal("Infinity"))])
    assert any(issue.code == "non_finite_volume" for issue in result.issues)
    assert result.valid_rows == 0


def test_zero_or_negative_prices_are_rejected():
    result = validate_bars([bar(open=Decimal("0"))])
    assert any(issue.code == "non_positive_price" for issue in result.issues)


def test_out_of_order_bars_are_detected_per_series():
    first = bar(timestamp=datetime(2026, 1, 6, tzinfo=UTC))
    second = bar(timestamp=datetime(2026, 1, 5, tzinfo=UTC))
    result = validate_bars([first, second])
    assert any(issue.code == "out_of_order_bar" for issue in result.issues)


def test_interleaved_series_are_checked_independently():
    first_a = bar(timestamp=datetime(2026, 1, 5, tzinfo=UTC))
    first_b = bar(
        instrument_id="OTHER",
        timestamp=datetime(2026, 1, 4, tzinfo=UTC),
    )
    second_a = bar(timestamp=datetime(2026, 1, 6, tzinfo=UTC))
    result = validate_bars([first_a, first_b, second_a])
    assert result.is_valid
