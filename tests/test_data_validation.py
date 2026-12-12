from datetime import datetime, timezone
from decimal import Decimal
from atlas_quant.data.validation import validate_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType

def bar(**overrides):
    values = dict(instrument_id="TEST", asset_class=AssetClass.EQUITY, venue="TEST",
                  timestamp=datetime(2026, 1, 5, tzinfo=timezone.utc), timeframe="1d",
                  open=Decimal("10"), high=Decimal("12"), low=Decimal("9"), close=Decimal("11"),
                  volume=Decimal("100"), volume_unit="shares", currency="USD",
                  volume_type=VolumeType.TRADED, source="test", adjustment="unadjusted")
    values.update(overrides)
    return MarketBar(**values)

def test_valid_bar_passes():
    report = validate_bars([bar()])
    assert report.is_valid and report.total_rows == 1

def test_duplicate_timestamp_detected():
    result = validate_bars([bar(), bar()])
    assert not result.is_valid and any(x.code == "duplicate_bar" for x in result.issues)

def test_invalid_high_detected():
    result = validate_bars([bar(high=Decimal("10.5"))])
    assert any(x.code == "invalid_high" for x in result.issues)

def test_negative_volume_detected():
    result = validate_bars([bar(volume=Decimal("-1"))])
    assert any(x.code == "negative_volume" for x in result.issues)

def test_empty_dataset_rejected():
    assert validate_bars([]).issues[0].code == "empty_dataset"
