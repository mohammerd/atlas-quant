import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.cli import main
from atlas_quant.data.dataset_manifest import default_manifest_path
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def _bars(asset_class: AssetClass, instrument_id: str, source: str) -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    result = []
    for index in range(6):
        close = Decimal(100 + index)
        result.append(MarketBar(
            instrument_id=instrument_id,
            asset_class=asset_class,
            venue="TEST_PROVIDER",
            timestamp=start + timedelta(days=index),
            timeframe="1d",
            open=close,
            high=close * Decimal("1.01"),
            low=close * Decimal("0.99"),
            close=close,
            volume=Decimal("1000"),
            volume_unit="shares" if asset_class is AssetClass.EQUITY else "BTC",
            currency="USD" if asset_class is AssetClass.EQUITY else "USDT",
            volume_type=VolumeType.TRADED,
            source=source,
            adjustment="unadjusted",
        ))
    return result


def test_binance_download_command_creates_provenance_sidecar(tmp_path, monkeypatch, capsys):
    output = tmp_path / "btc.csv"
    bars = _bars(AssetClass.CRYPTO, "BTC/USDT", "binance_spot_public_api")
    monkeypatch.setattr(
        "atlas_quant.cli.fetch_binance_spot_bars",
        lambda *args, **kwargs: bars,
    )
    monkeypatch.setattr("sys.argv", [
        "atlas", "data", "fetch-binance",
        "--symbol", "BTCUSDT",
        "--quote", "USDT",
        "--interval", "1d",
        "--limit", "100",
        "--output", str(output),
    ])

    assert main() == 0
    capsys.readouterr()
    manifest_path = default_manifest_path(output)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["provider"] == "binance_public_spot"
    assert manifest["request_parameters"] == {
        "interval": "1d",
        "limit": "100",
        "symbol": "BTCUSDT",
    }
    assert manifest["retrieved_at"].endswith("Z")
    assert manifest["data_rights_status"] == "unverified"


def test_alpha_vantage_download_manifest_never_stores_api_key(tmp_path, monkeypatch, capsys):
    output = tmp_path / "equity.csv"
    api_key = "ATLAS_TEST_SECRET_KEY_DO_NOT_STORE"
    bars = _bars(AssetClass.EQUITY, "TEST", "alpha_vantage_time_series_daily")
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", api_key)
    monkeypatch.setattr(
        "atlas_quant.cli.fetch_alpha_vantage_equity_daily",
        lambda *args, **kwargs: bars,
    )
    monkeypatch.setattr("sys.argv", [
        "atlas", "data", "fetch-av-equity",
        "--symbol", "TEST",
        "--currency", "USD",
        "--output", str(output),
    ])

    assert main() == 0
    capsys.readouterr()
    manifest_path = default_manifest_path(output)
    manifest_text = manifest_path.read_text(encoding="utf-8")

    assert api_key not in manifest_text
    manifest = json.loads(manifest_text)
    assert manifest["provider"] == "alpha_vantage"
    assert manifest["corporate_action_coverage"] == "not_included_unadjusted_ohlcv"
    assert manifest["request_parameters"]["function"] == "TIME_SERIES_DAILY"
    assert "apikey" not in manifest["request_parameters"]
