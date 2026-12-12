import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import default_manifest_path
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def make_bars() -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = []
    for index in range(6):
        close = Decimal(100 + index)
        bars.append(MarketBar(
            instrument_id="CLI-EQUITY",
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
            source="cli_test_fixture",
            adjustment="unadjusted",
        ))
    return bars


def test_create_and_verify_manifest_commands(tmp_path, monkeypatch, capsys):
    input_path = tmp_path / "bars.csv"
    write_bars(input_path, make_bars())
    monkeypatch.setattr("sys.argv", [
        "atlas", "data", "create-manifest",
        "--input", str(input_path),
        "--provider", "manual_import",
        "--endpoint", "not_recorded",
        "--request-parameter", "symbol=CLI-EQUITY",
        "--corporate-action-coverage", "not_assessed",
    ])

    assert main() == 0
    created = json.loads(capsys.readouterr().out)
    assert created["provider"] == "manual_import"
    assert created["retrieved_at"] is None
    assert created["data_rights_status"] == "unverified"
    assert default_manifest_path(input_path).is_file()

    monkeypatch.setattr(
        "sys.argv",
        ["atlas", "data", "verify-manifest", "--input", str(input_path)],
    )
    assert main() == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["verified"] is True
