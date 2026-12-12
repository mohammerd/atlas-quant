from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json

import pytest

from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import (
    create_dataset_manifest,
    default_manifest_path,
    read_dataset_manifest,
    verify_dataset_manifest,
)
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def make_bars(count: int = 6) -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = []
    for index in range(count):
        close = Decimal(100 + index)
        bars.append(MarketBar(
            instrument_id="TEST-EQUITY",
            asset_class=AssetClass.EQUITY,
            venue="TEST_EXCHANGE",
            timestamp=start + timedelta(days=index),
            timeframe="1d",
            open=close,
            high=close * Decimal("1.01"),
            low=close * Decimal("0.99"),
            close=close,
            volume=Decimal("1000"),
            volume_unit="shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="test_fixture",
            adjustment="unadjusted",
        ))
    return bars


def test_manifest_records_provenance_and_verifies_csv_checksum(tmp_path):
    csv_path = tmp_path / "equity.csv"
    bars = make_bars()
    write_bars(csv_path, bars)

    manifest = create_dataset_manifest(
        csv_path,
        bars,
        provider="test_provider",
        endpoint="https://data.example.test/history",
        retrieved_at=datetime(2025, 2, 1, tzinfo=UTC),
        request_parameters={"symbol": "TEST", "interval": "1d"},
        corporate_action_coverage="not_included_unadjusted_ohlcv",
    )

    sidecar = default_manifest_path(csv_path)
    assert sidecar.is_file()
    assert manifest.file_name == csv_path.name
    assert manifest.row_count == len(bars)
    assert manifest.start_timestamp == bars[0].timestamp.isoformat().replace("+00:00", "Z")
    assert manifest.end_timestamp == bars[-1].timestamp.isoformat().replace("+00:00", "Z")
    assert manifest.adjustment_policy == "unadjusted"
    assert manifest.data_rights_status == "unverified"
    assert verify_dataset_manifest(csv_path) == read_dataset_manifest(sidecar)


def test_manifest_detects_csv_changes_after_creation(tmp_path):
    csv_path = tmp_path / "equity.csv"
    bars = make_bars()
    write_bars(csv_path, bars)
    create_dataset_manifest(
        csv_path,
        bars,
        provider="test_provider",
        endpoint="local_file",
    )

    csv_path.write_text(csv_path.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_dataset_manifest(csv_path)


def test_manifest_rejects_mixed_instruments(tmp_path):
    csv_path = tmp_path / "mixed.csv"
    bars = make_bars()
    mixed = [*bars[:-1], replace(bars[-1], instrument_id="OTHER-EQUITY")]
    write_bars(csv_path, mixed)

    with pytest.raises(ValueError, match="one instrument_id"):
        create_dataset_manifest(
            csv_path,
            mixed,
            provider="test_provider",
            endpoint="local_file",
        )


def test_manifest_rejects_bars_that_do_not_match_the_csv(tmp_path):
    csv_path = tmp_path / "equity.csv"
    bars = make_bars()
    write_bars(csv_path, bars)
    mismatched = [*bars[:-1], replace(bars[-1], volume=Decimal("999"))]

    with pytest.raises(ValueError, match="do not exactly match"):
        create_dataset_manifest(
            csv_path,
            mismatched,
            provider="test_provider",
            endpoint="local_file",
        )


def test_manifest_rejects_endpoint_credentials(tmp_path):
    csv_path = tmp_path / "equity.csv"
    bars = make_bars()
    write_bars(csv_path, bars)

    with pytest.raises(ValueError, match="embedded credentials"):
        create_dataset_manifest(
            csv_path,
            bars,
            provider="test_provider",
            endpoint="https://user:password@example.test/history",
        )


@pytest.mark.parametrize(
    "secret_key",
    [
        "api_key", "api-key", "auth", "Authorization", "access_key",
        "client_secret", "key", "apiKey", "privateKey",
    ],
)
def test_manifest_rejects_secret_request_parameter_aliases(tmp_path, secret_key):
    csv_path = tmp_path / "equity.csv"
    bars = make_bars()
    write_bars(csv_path, bars)

    with pytest.raises(ValueError, match="secret-like"):
        create_dataset_manifest(
            csv_path,
            bars,
            provider="test_provider",
            endpoint="local_file",
            request_parameters={secret_key: "must-not-be-stored"},
        )


def test_manifest_rejects_naive_retrieval_timestamp(tmp_path):
    csv_path = tmp_path / "equity.csv"
    bars = make_bars()
    write_bars(csv_path, bars)

    with pytest.raises(ValueError, match="timezone-aware"):
        create_dataset_manifest(
            csv_path,
            bars,
            provider="test_provider",
            endpoint="local_file",
            retrieved_at=datetime(2025, 2, 1),
        )


def test_manifest_reader_rejects_unknown_schema(tmp_path):
    csv_path = tmp_path / "equity.csv"
    bars = make_bars()
    write_bars(csv_path, bars)
    create_dataset_manifest(
        csv_path,
        bars,
        provider="test_provider",
        endpoint="local_file",
    )
    sidecar = default_manifest_path(csv_path)
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    payload["schema_version"] = "future.schema"
    sidecar.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="unsupported manifest schema"):
        read_dataset_manifest(sidecar)
