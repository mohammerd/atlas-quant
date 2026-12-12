import json
from unittest.mock import patch
from atlas_quant.data.alpha_vantage import fetch_alpha_vantage_equity_daily, fetch_alpha_vantage_fx_daily
from atlas_quant.data.binance_public import fetch_binance_spot_bars
from atlas_quant.models import AssetClass, VolumeType

class FakeResponse:
    def __init__(self, payload):
        self.payload = payload.encode("utf-8")
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, traceback):
        return False
    def read(self):
        return self.payload

def test_binance_public_adapter_maps_spot_kline():
    payload = [[1767571200000, "90000", "92000", "89000", "91000", "12.5"]]
    with patch("atlas_quant.data.binance_public.urlopen", return_value=FakeResponse(json.dumps(payload))):
        bars = fetch_binance_spot_bars("BTCUSDT", limit=1)
    assert bars[0].instrument_id == "BTC/USDT"
    assert bars[0].asset_class is AssetClass.CRYPTO
    assert bars[0].volume_type is VolumeType.TRADED

def test_alpha_vantage_equity_adapter_maps_daily_csv():
    data = "timestamp,open,high,low,close,volume\n2026-01-05,100,104,99,103,1200\n"
    with patch("atlas_quant.data.alpha_vantage.urlopen", return_value=FakeResponse(data)):
        bars = fetch_alpha_vantage_equity_daily("SPY", currency="USD", api_key="test")
    assert bars[0].asset_class is AssetClass.EQUITY and bars[0].volume_unit == "shares"

def test_alpha_vantage_fx_does_not_fake_volume():
    data = "timestamp,open,high,low,close\n2026-01-05,1.10,1.11,1.09,1.105\n"
    with patch("atlas_quant.data.alpha_vantage.urlopen", return_value=FakeResponse(data)):
        bars = fetch_alpha_vantage_fx_daily("EUR", "USD", api_key="test")
    assert bars[0].asset_class is AssetClass.FX
    assert bars[0].volume_type is VolumeType.NOT_AVAILABLE

def test_alpha_vantage_requires_key():
    try:
        fetch_alpha_vantage_equity_daily("SPY", currency="USD", api_key="")
    except ValueError as exc:
        assert "API key is required" in str(exc)
    else:
        raise AssertionError("Expected missing API key to be rejected")
