import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import create_dataset_manifest

from atlas_quant.data.duckdb_analytics import profile_parquet
from atlas_quant.data.parquet_store import (
    SCHEMA_VERSION,
    read_bars_parquet,
    read_parquet_metadata,
    sha256_file,
    write_bars_parquet,
)
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def _bars() -> list[MarketBar]:
    offset = timezone(timedelta(hours=5, minutes=30))
    first_close = Decimal("100.123456789012345678901234567890")
    second_close = Decimal("101.234567890123456789012345678901")
    return [
        MarketBar(
            instrument_id="TEST-EQUITY",
            asset_class=AssetClass.EQUITY,
            venue="TEST_EXCHANGE",
            timestamp=datetime(2025, 1, 1, 9, 30, tzinfo=offset),
            timeframe="1d",
            open=first_close - Decimal("1"),
            high=first_close + Decimal("1"),
            low=first_close - Decimal("2"),
            close=first_close,
            volume=Decimal("1234567890.123456"),
            volume_unit="shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="test_fixture",
            adjustment="split_adjusted_fixture",
        ),
        MarketBar(
            instrument_id="TEST-EQUITY",
            asset_class=AssetClass.EQUITY,
            venue="TEST_EXCHANGE",
            timestamp=datetime(2025, 1, 2, 9, 30, tzinfo=offset),
            timeframe="1d",
            open=second_close - Decimal("1"),
            high=second_close + Decimal("1"),
            low=second_close - Decimal("2"),
            close=second_close,
            volume=Decimal("987654321.654321"),
            volume_unit="shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="test_fixture",
            adjustment="split_adjusted_fixture",
        ),
    ]


def test_parquet_round_trip_preserves_decimal_values_and_utc_timestamps(tmp_path):
    destination = tmp_path / "bars.parquet"
    source = _bars()
    digest = write_bars_parquet(
        destination,
        source,
        metadata={
            "source_csv_sha256": "a" * 64,
            "source_manifest_status": "verified",
        },
    )

    restored = read_bars_parquet(destination)

    assert restored == source
    assert restored[0].close == Decimal("100.123456789012345678901234567890")
    assert restored[0].timestamp.utcoffset() == timedelta(0)
    assert digest == sha256_file(destination)
    assert read_parquet_metadata(destination) == {
        "source_csv_sha256": "a" * 64,
        "source_manifest_status": "verified",
    }


def test_parquet_schema_records_version_and_exact_numeric_types(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    destination = tmp_path / "bars.parquet"
    write_bars_parquet(destination, _bars())

    schema = pq.ParquetFile(destination).schema_arrow

    assert schema.metadata[b"atlas.schema_version"].decode() == SCHEMA_VERSION
    assert pa.types.is_decimal(schema.field("close").type)
    assert schema.field("close").type.scale == 30
    assert schema.field("timestamp").type.tz == "UTC"


def test_parquet_write_rejects_empty_and_invalid_data(tmp_path):
    from dataclasses import replace

    with pytest.raises(ValueError, match="empty"):
        write_bars_parquet(tmp_path / "empty.parquet", [])

    invalid = _bars()
    invalid[0] = replace(invalid[0], high=invalid[0].low)
    with pytest.raises(ValueError, match="validation"):
        write_bars_parquet(tmp_path / "invalid.parquet", invalid)


def test_parquet_write_rejects_decimal_precision_above_arrow_decimal128(tmp_path):
    from dataclasses import replace

    bars = _bars()
    huge = Decimal("9" * 39)
    bars[0] = replace(
        bars[0],
        open=huge,
        high=Decimal("1" + "0" * 39),
        low=Decimal("1" + "0" * 38),
        close=huge,
    )
    with pytest.raises(ValueError, match="precision exceeds 38"):
        write_bars_parquet(tmp_path / "too-precise.parquet", bars)


def test_parquet_destination_is_not_overwritten_without_explicit_permission(tmp_path):
    from dataclasses import replace

    destination = tmp_path / "bars.parquet"
    write_bars_parquet(destination, _bars())
    first_digest = sha256_file(destination)

    with pytest.raises(FileExistsError):
        write_bars_parquet(destination, _bars())

    replacement = _bars()
    replacement[0] = replace(replacement[0], source="replacement_fixture")
    replacement_digest = write_bars_parquet(destination, replacement, overwrite=True)

    assert replacement_digest != first_digest
    assert read_bars_parquet(destination)[0].source == "replacement_fixture"


def test_duckdb_profile_reports_series_coverage_and_source_metadata(tmp_path):
    destination = tmp_path / "bars.parquet"
    write_bars_parquet(
        destination,
        _bars(),
        metadata={"source_manifest_status": "verified"},
    )

    profile = profile_parquet(destination)

    assert profile["row_count"] == 2
    assert profile["series_count"] == 1
    assert profile["source_metadata"]["source_manifest_status"] == "verified"
    assert profile["validation_scope"].startswith("schema_verified")
    series = profile["series"][0]
    assert series["instrument_id"] == "TEST-EQUITY"
    assert series["observations"] == 2
    assert series["start_timestamp"] == "2025-01-01T04:00:00Z"


def test_parquet_cli_export_validate_and_profile(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source.csv"
    destination = tmp_path / "source.parquet"
    bars = _bars()
    write_bars(source, bars)
    create_dataset_manifest(
        source,
        bars,
        provider="test_provider",
        endpoint="not_recorded",
    )

    monkeypatch.setattr(
        "sys.argv",
        ["atlas", "data", "export-parquet", "--input", str(source), "--output", str(destination)],
    )
    assert main() == 0
    exported = json.loads(capsys.readouterr().out)
    assert exported["row_count"] == 2
    assert exported["source_manifest_status"] == "verified"
    assert exported["source_data_rights_status"] == "unverified"
    assert destination.is_file()

    monkeypatch.setattr(
        "sys.argv", ["atlas", "data", "validate-parquet", "--input", str(destination)]
    )
    assert main() == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["valid"] is True
    assert validated["valid_rows"] == 2

    monkeypatch.setattr(
        "sys.argv", ["atlas", "data", "profile-parquet", "--input", str(destination)]
    )
    assert main() == 0
    profiled = json.loads(capsys.readouterr().out)
    assert profiled["row_count"] == 2
    assert profiled["series_count"] == 1
