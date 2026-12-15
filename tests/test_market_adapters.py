import json
from unittest.mock import patch

import pytest

from atlas_quant.data.alpha_vantage import (
    fetch_alpha_vantage_equity_daily,
    fetch_alpha_vantage_fx_daily,
)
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
    with patch(
        "atlas_quant.data.binance_public.urlopen",
        return_value=FakeResponse(json.dumps(payload)),
    ):
        bars = fetch_binance_spot_bars("BTCUSDT", limit=1)
    assert bars[0].instrument_id == "BTC/USDT"
    assert bars[0].asset_class is AssetClass.CRYPTO
    assert bars[0].volume_type is VolumeType.TRADED


def test_binance_public_adapter_supports_eth_spot_pair():
    payload = [[1767571200000, "3000", "3100", "2900", "3050", "100"]]
    with patch(
        "atlas_quant.data.binance_public.urlopen",
        return_value=FakeResponse(json.dumps(payload)),
    ):
        bars = fetch_binance_spot_bars("ETHUSDT", quote_asset="USDT", limit=1)

    assert bars[0].instrument_id == "ETH/USDT"
    assert bars[0].asset_class is AssetClass.CRYPTO
    assert bars[0].volume_unit == "ETH"
    assert bars[0].currency == "USDT"


def test_alpha_vantage_equity_adapter_maps_daily_csv():
    data = "timestamp,open,high,low,close,volume\n2026-01-05,100,104,99,103,1200\n"
    with patch(
        "atlas_quant.data.alpha_vantage.urlopen",
        return_value=FakeResponse(data),
    ):
        bars = fetch_alpha_vantage_equity_daily(
            "SPY",
            currency="USD",
            api_key="test",
        )
    assert bars[0].asset_class is AssetClass.EQUITY
    assert bars[0].volume_unit == "shares"


def test_alpha_vantage_fx_does_not_fake_volume():
    data = "timestamp,open,high,low,close\n2026-01-05,1.10,1.11,1.09,1.105\n"
    with patch(
        "atlas_quant.data.alpha_vantage.urlopen",
        return_value=FakeResponse(data),
    ):
        bars = fetch_alpha_vantage_fx_daily(
            "EUR",
            "USD",
            api_key="test",
        )
    assert bars[0].asset_class is AssetClass.FX
    assert bars[0].volume_type is VolumeType.NOT_AVAILABLE


def test_alpha_vantage_requires_key():
    with pytest.raises(ValueError, match="API key is required"):
        fetch_alpha_vantage_equity_daily("SPY", currency="USD", api_key="")


def test_binance_timeout_fails_closed():
    with patch(
        "atlas_quant.data.binance_public.urlopen",
        side_effect=TimeoutError("socket timed out"),
    ):
        with pytest.raises(RuntimeError, match="Binance public data request failed"):
            fetch_binance_spot_bars("BTCUSDT")


def test_binance_provider_error_payload_is_rejected():
    payload = {"code": -1003, "msg": "Too many requests"}
    with patch(
        "atlas_quant.data.binance_public.urlopen",
        return_value=FakeResponse(json.dumps(payload)),
    ):
        with pytest.raises(RuntimeError, match="Too many requests"):
            fetch_binance_spot_bars("BTCUSDT")


def test_binance_malformed_candle_is_rejected():
    payload = [[1767571200000, "90000", "92000"]]
    with patch(
        "atlas_quant.data.binance_public.urlopen",
        return_value=FakeResponse(json.dumps(payload)),
    ):
        with pytest.raises(RuntimeError, match="Malformed Binance kline row"):
            fetch_binance_spot_bars("BTCUSDT")


def test_alpha_vantage_rate_limit_payload_is_rejected():
    payload = '{"Note":"API call frequency is limited"}'
    with patch(
        "atlas_quant.data.alpha_vantage.urlopen",
        return_value=FakeResponse(payload),
    ):
        with pytest.raises(RuntimeError, match="non-CSV data"):
            fetch_alpha_vantage_equity_daily(
                "SPY",
                currency="USD",
                api_key="test",
            )


def test_alpha_vantage_network_timeout_fails_closed():
    with patch(
        "atlas_quant.data.alpha_vantage.urlopen",
        side_effect=TimeoutError("socket timed out"),
    ):
        with pytest.raises(RuntimeError, match="Alpha Vantage request failed"):
            fetch_alpha_vantage_equity_daily(
                "SPY",
                currency="USD",
                api_key="test",
            )



def test_alpha_vantage_normalizes_newest_first_rows_to_chronological_order():
    data = (
        "timestamp,open,high,low,close,volume\n"
        "2026-01-06,101,105,100,104,1100\n"
        "2026-01-05,100,104,99,103,1200\n"
    )
    with patch(
        "atlas_quant.data.alpha_vantage.urlopen",
        return_value=FakeResponse(data),
    ):
        bars = fetch_alpha_vantage_equity_daily(
            "SPY",
            currency="USD",
            api_key="test",
        )

    assert [bar.timestamp.day for bar in bars] == [5, 6]
