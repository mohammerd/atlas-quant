import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def make_bars(asset_class: AssetClass) -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    currency = "USDT" if asset_class is AssetClass.CRYPTO else "USD"
    venue = "TEST_SPOT" if asset_class is AssetClass.CRYPTO else "TEST_EXCHANGE"
    instrument = "BTC/USDT" if asset_class is AssetClass.CRYPTO else "TEST-EQUITY"
    unit = "BTC" if asset_class is AssetClass.CRYPTO else "shares"
    prices = [100, 99, 98, 101, 104, 107, 110, 108]
    bars = []
    for index, price in enumerate(prices):
        close = Decimal(str(price))
        bars.append(MarketBar(
            instrument_id=instrument,
            asset_class=asset_class,
            venue=venue,
            timestamp=start + timedelta(days=index),
            timeframe="1d",
            open=close,
            high=close * Decimal("1.01"),
            low=close * Decimal("0.99"),
            close=close,
            volume=Decimal("1000"),
            volume_unit=unit,
            currency=currency,
            volume_type=VolumeType.TRADED,
            source="cli_test_fixture",
            adjustment="unadjusted",
        ))
    return bars


@pytest.mark.parametrize(
    ("asset_class", "expected_periods"),
    [(AssetClass.EQUITY, 252), (AssetClass.CRYPTO, 365)],
)
def test_research_cli_runs_and_emits_comparable_json(
    asset_class, expected_periods, tmp_path, monkeypatch, capsys
):
    input_path = tmp_path / "bars.csv"
    write_bars(input_path, make_bars(asset_class))
    monkeypatch.setattr(sys, "argv", [
        "atlas", "research", "backtest", "--input", str(input_path),
        "--fast-window", "2", "--slow-window", "3", "--fee-bps", "0",
        "--slippage-bps", "0",
        "--run-dir", str(tmp_path / "runs"),
    ])

    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["research_only"] is True
    assert result["data"]["asset_class"] == asset_class.value
    assert result["data"]["observations"] == 8
    assert result["assumptions"]["periods_per_year"] == expected_periods
    assert result["strategy"]["name"] == "moving_average_trend"
    assert result["buy_and_hold_benchmark"]["name"] == "buy_and_hold"
    assert result["execution_model"] == "signal_at_close_filled_next_close"
    assert result["run"]["run_id"]
    artifact = tmp_path / "runs" / result["run"]["artifact_file"]
    persisted = json.loads(artifact.read_text(encoding="utf-8"))
    assert persisted["dataset"]["sha256"]
    assert persisted["config"]["fee_bps"] == 0.0
