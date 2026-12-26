import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import create_dataset_manifest
from atlas_quant.models import AssetClass, MarketBar, VolumeType


START = datetime(2026, 1, 1, tzinfo=UTC)
AS_OF = "2026-01-05T00:00:00Z"


def make_bars(days: tuple[int, ...]) -> list[MarketBar]:
    bars = []
    for day in days:
        price = Decimal("100") + Decimal(day)
        bars.append(MarketBar(
            instrument_id="BTC/USDT",
            asset_class=AssetClass.CRYPTO,
            venue="BINANCE_SPOT",
            timestamp=START + timedelta(days=day),
            timeframe="1d",
            open=price,
            high=price + Decimal("1"),
            low=price - Decimal("1"),
            close=price,
            volume=Decimal("2.5"),
            volume_unit="BTC",
            currency="USDT",
            volume_type=VolumeType.TRADED,
            source="binance_spot_public_api",
            adjustment="unadjusted",
        ))
    return bars


def write_binance_dataset(path, days: tuple[int, ...]) -> None:
    bars = make_bars(days)
    write_bars(path, bars)
    create_dataset_manifest(
        path,
        bars,
        provider="Binance Spot public market-data API",
        endpoint="https://data-api.binance.vision/api/v3/klines",
        retrieved_at=datetime(2026, 1, 4, 12, tzinfo=UTC),
        request_parameters={
            "symbol": "BTCUSDT",
            "interval": "1d",
            "start": START.isoformat(),
            "end_exclusive": (START + timedelta(days=3)).isoformat(),
        },
        corporate_action_coverage="not_applicable_crypto_spot",
    )


def test_check_binance_history_cli_reports_complete_technical_coverage(
    tmp_path, monkeypatch, capsys
):
    dataset = tmp_path / "BTCUSDT-1d.csv"
    write_binance_dataset(dataset, (0, 1, 2))
    monkeypatch.setattr(
        sys,
        "argv",
        ["atlas", "data", "check-binance-history", "--input", str(dataset), "--as-of", AS_OF],
    )

    assert main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["technically_complete"] is True
    assert payload["expected_bar_count"] == 3
    assert payload["actual_bar_count"] == 3
    assert payload["data_rights_status"] == "unverified"
    assert "data_rights_unverified" in payload["warnings"]


def test_check_binance_history_cli_returns_nonzero_for_missing_candle(
    tmp_path, monkeypatch, capsys
):
    dataset = tmp_path / "BTCUSDT-1d.csv"
    write_binance_dataset(dataset, (0, 2))
    monkeypatch.setattr(
        sys,
        "argv",
        ["atlas", "data", "check-binance-history", "--input", str(dataset), "--as-of", AS_OF],
    )

    assert main() == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["technically_complete"] is False
    assert payload["missing_bar_count"] == 1
    assert "missing_candles" in payload["blocking_reasons"]


def test_check_binance_history_cli_requires_csv_manifest_input(
    tmp_path, monkeypatch, capsys
):
    dataset = tmp_path / "BTCUSDT-1d.parquet"
    dataset.write_text("not a real parquet file", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        ["atlas", "data", "check-binance-history", "--input", str(dataset)],
    )

    assert main() == 2
    assert "requires a CSV with a verified manifest" in capsys.readouterr().err
