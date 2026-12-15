import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import create_dataset_manifest
from atlas_quant.data.inventory import build_dataset_inventory, write_dataset_inventory
from atlas_quant.data.parquet_store import write_bars_parquet
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def _bars(instrument_id: str = "TEST-EQUITY") -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    result = []
    for index in range(6):
        close = Decimal(100 + index)
        result.append(
            MarketBar(
                instrument_id=instrument_id,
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
                source="inventory_test",
                adjustment="unadjusted",
            )
        )
    return result


def test_inventory_reports_verified_and_missing_manifests(tmp_path):
    root = tmp_path / "datasets"
    root.mkdir()
    verified_path = root / "verified.csv"
    missing_path = root / "missing.csv"
    write_bars(verified_path, _bars())
    write_bars(missing_path, _bars("MISSING-MANIFEST"))
    create_dataset_manifest(
        verified_path,
        _bars(),
        provider="test_provider",
        endpoint="not_recorded",
    )

    inventory = build_dataset_inventory(root)

    assert inventory["dataset_count"] == 2
    records = {item["file_name"]: item for item in inventory["datasets"]}
    assert records["verified.csv"]["validation_status"] == "valid"
    assert records["verified.csv"]["manifest_status"] == "verified"
    assert records["verified.csv"]["manifest_provider"] == "test_provider"
    assert records["verified.csv"]["data_rights_status"] == "unverified"
    assert records["missing.csv"]["manifest_status"] == "missing"
    assert records["missing.csv"]["data_rights_status"] == "unverified"
    assert inventory["summary"]["manifest_verified"] == 1
    assert inventory["summary"]["manifest_missing"] == 1


def test_inventory_detects_checksum_mismatch(tmp_path):
    root = tmp_path / "datasets"
    root.mkdir()
    path = root / "bars.csv"
    write_bars(path, _bars())
    create_dataset_manifest(path, _bars(), provider="test_provider", endpoint="not_recorded")
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    inventory = build_dataset_inventory(root)
    record = inventory["datasets"][0]

    assert record["validation_status"] == "valid"
    assert record["manifest_status"] == "invalid"
    assert inventory["summary"]["manifest_invalid"] == 1


def test_inventory_skips_hidden_directories_and_symlinked_csvs(tmp_path):
    root = tmp_path / "datasets"
    root.mkdir()
    hidden = root / ".private"
    hidden.mkdir()
    write_bars(hidden / "hidden.csv", _bars())
    outside = tmp_path / "outside.csv"
    write_bars(outside, _bars())
    (root / "linked.csv").symlink_to(outside)

    inventory = build_dataset_inventory(root)

    assert inventory["dataset_count"] == 0


def test_inventory_is_empty_for_missing_root_and_limits_files(tmp_path):
    missing = build_dataset_inventory(tmp_path / "not-created")
    assert missing["root_exists"] is False
    assert missing["dataset_count"] == 0

    root = tmp_path / "datasets"
    root.mkdir()
    write_bars(root / "a.csv", _bars("A"))
    write_bars(root / "b.csv", _bars("B"))
    limited = build_dataset_inventory(root, max_files=1)
    assert limited["dataset_count"] == 1
    assert limited["truncated"] is True

    with pytest.raises(ValueError):
        build_dataset_inventory(root, max_files=0)


def test_inventory_output_is_json_and_excludes_csv_values(tmp_path):
    root = tmp_path / "datasets"
    root.mkdir()
    write_bars(root / "bars.csv", _bars())
    inventory = build_dataset_inventory(root)
    output = write_dataset_inventory(inventory, tmp_path / ".atlas" / "inventory.json")

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "atlas.dataset-inventory.v1"
    assert payload["datasets"][0]["instrument_ids"] == ["TEST-EQUITY"]
    assert "100.00" not in output.read_text(encoding="utf-8")


def test_inventory_cli_writes_default_json_report(tmp_path, monkeypatch, capsys):
    root = tmp_path / "datasets"
    root.mkdir()
    write_bars(root / "bars.csv", _bars())
    output = tmp_path / ".atlas" / "inventory.json"

    monkeypatch.setattr(
        "sys.argv",
        [
            "atlas",
            "data",
            "inventory",
            "--root",
            str(root),
            "--output",
            str(output),
        ],
    )

    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["dataset_count"] == 1
    assert output.is_file()



def test_inventory_isolates_short_csv_rows_and_continues_scan(tmp_path):
    root = tmp_path / "datasets"
    root.mkdir()
    valid_path = root / "valid.csv"
    malformed_path = root / "malformed.csv"
    write_bars(valid_path, _bars())
    lines = valid_path.read_text(encoding="utf-8").splitlines()
    malformed_path.write_text(
        lines[0] + "\\n" + ",".join(lines[1].split(",")[:-1]) + "\\n",
        encoding="utf-8",
    )

    inventory = build_dataset_inventory(root)
    records = {item["file_name"]: item for item in inventory["datasets"]}

    assert records["malformed.csv"]["validation_status"] == "unreadable"
    assert records["malformed.csv"]["validation_issues"][0]["code"] == "csv_unreadable"
    assert records["valid.csv"]["validation_status"] == "valid"
    assert inventory["dataset_count"] == 2


def test_inventory_includes_parquet_and_keeps_embedded_provenance_as_claims(tmp_path):
    root = tmp_path / "datasets"
    root.mkdir()
    path = root / "processed" / "bars.parquet"
    path.parent.mkdir()
    metadata = {
        "source_csv_sha256": "a" * 64,
        "source_manifest_status": "verified",
        "source_manifest_sha256": "b" * 64,
        "source_provider": "claimed_provider",
        "source_data_rights_status": "verified",
    }
    write_bars_parquet(path, _bars("PARQUET-EQUITY"), metadata=metadata)

    inventory = build_dataset_inventory(root)
    assert inventory["dataset_count"] == 1
    record = inventory["datasets"][0]

    assert record["dataset_format"] == "parquet"
    assert record["instrument_ids"] == ["PARQUET-EQUITY"]
    assert record["validation_status"] == "valid"
    assert record["manifest_status"] == "missing"
    assert record["data_rights_status"] == "unverified"
    assert record["embedded_source_csv_sha256_claim"] == "a" * 64
    assert record["embedded_source_manifest_status_claim"] == "verified"
    assert record["embedded_source_manifest_sha256_claim"] == "b" * 64
    assert record["embedded_source_provider_claim"] == "claimed_provider"
    assert record["embedded_data_rights_status_claim"] == "verified"
    assert inventory["summary"]["manifest_missing"] == 1
    assert inventory["summary"]["data_rights_unverified"] == 1


def test_inventory_reports_invalid_parquet_without_stopping_scan(tmp_path):
    root = tmp_path / "datasets"
    root.mkdir()
    invalid_path = root / "invalid.parquet"
    invalid_path.write_bytes(b"not a parquet file")
    write_bars(root / "valid.csv", _bars("VALID-EQUITY"))

    inventory = build_dataset_inventory(root)
    records = {item["file_name"]: item for item in inventory["datasets"]}

    assert records["invalid.parquet"]["dataset_format"] == "parquet"
    assert records["invalid.parquet"]["validation_status"] == "unreadable"
    assert records["invalid.parquet"]["validation_issues"][0]["code"] == "parquet_unreadable"
    assert records["valid.csv"]["validation_status"] == "valid"
    assert inventory["dataset_count"] == 2
