import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from importlib.util import find_spec

import pytest

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def make_bars(count: int = 300) -> list[MarketBar]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    close = 100.0
    result = []
    for index in range(count):
        phase = (index // 31) % 4
        drift = (0.002, -0.0015, 0.0012, -0.0008)[phase]
        shock = ((index * 17) % 11 - 5) * 0.0007
        close *= 1 + drift + shock
        value = Decimal(f"{close:.8f}")
        result.append(MarketBar(
            instrument_id="SIM-WALK-CLI", asset_class=AssetClass.EQUITY,
            venue="SYNTHETIC_CLI", timestamp=start + timedelta(days=index),
            timeframe="1d", open=value, high=value * Decimal("1.01"),
            low=value * Decimal("0.99"), close=value, volume=Decimal("10000"),
            volume_unit="synthetic_units", currency="USD",
            volume_type=VolumeType.TRADED, source="synthetic_cli_test",
            adjustment="unadjusted_synthetic",
        ))
    return result


@pytest.mark.skipif(find_spec("lightgbm") is None, reason="install the optional research extra")
def test_walk_forward_cli_emits_research_only_report(tmp_path, monkeypatch, capsys):
    input_path = tmp_path / "synthetic.csv"
    write_bars(input_path, make_bars())
    monkeypatch.setattr("sys.argv", [
        "atlas", "research", "walk-forward-lightgbm",
        "--input", str(input_path),
        "--rounds", "20",
        "--early-stopping-rounds", "5",
        "--min-data-in-leaf", "5",
        "--seed", "19",
        "--run-dir", str(tmp_path / "runs"),
    ])

    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["research_only"] is True
    assert result["experiment"] == "lightgbm_walk_forward_next_period_direction"
    assert result["evaluation"]["fold_count"] >= 2
    assert result["execution"].startswith("none;")
    assert result["run"]["artifact_file"]
