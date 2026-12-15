from types import SimpleNamespace
from unittest.mock import patch

import pytest

from atlas_quant.data.ccxt_public import fetch_ccxt_spot_bars
from atlas_quant.models import AssetClass, VolumeType


CANDLES = [[1797033600000, "90000", "92000", "89000", "91000", "12.5"]]


def _fake_ccxt_module(
    *,
    symbol="BTC/USD",
    market=None,
    fetch_support=True,
    candles=None,
    state=None,
):
    state = state if state is not None else {}

    class FakeExchange:
        def __init__(self, config):
            state["config"] = config
            self.has = {"fetchOHLCV": fetch_support}
            self.timeframes = {"1d": "1d", "1h": "1h"}
            base, quote = symbol.split("/", maxsplit=1)
            self.markets = {
                symbol: market if market is not None else {
                    "symbol": symbol,
                    "base": base,
                    "quote": quote,
                    "spot": True,
                }
            }

        def load_markets(self):
            state["markets_loaded"] = True
            return self.markets

        def fetch_ohlcv(self, symbol, timeframe, since, limit):
            state["request"] = (symbol, timeframe, since, limit)
            return CANDLES if candles is None else candles

        def close(self):
            state["closed"] = True

    return SimpleNamespace(exchanges=["kraken"], kraken=FakeExchange)


def test_ccxt_spot_adapter_maps_public_ohlcv_and_uses_no_credentials():
    state = {}
    module = _fake_ccxt_module(state=state)
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        bars = fetch_ccxt_spot_bars("KRAKEN", "BTC/USD", limit=1)

    assert len(bars) == 1
    assert bars[0].instrument_id == "BTC/USD"
    assert bars[0].asset_class is AssetClass.CRYPTO
    assert bars[0].venue == "KRAKEN_SPOT"
    assert bars[0].volume_type is VolumeType.TRADED
    assert bars[0].volume_unit == "BTC"
    assert bars[0].currency == "USD"
    assert bars[0].source == "ccxt_kraken_public_api"
    assert bars[0].timestamp.tzinfo is not None
    assert state["config"] == {"enableRateLimit": True, "timeout": 20_000}
    assert state["request"] == ("BTC/USD", "1d", None, 1)
    assert state["markets_loaded"] is True
    assert state["closed"] is True


def test_ccxt_adapter_supports_eth_as_a_generic_spot_pair():
    module = _fake_ccxt_module(symbol="ETH/USD")
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        bars = fetch_ccxt_spot_bars("kraken", "ETH/USD", limit=1)

    assert bars[0].instrument_id == "ETH/USD"
    assert bars[0].asset_class is AssetClass.CRYPTO
    assert bars[0].volume_unit == "ETH"
    assert bars[0].currency == "USD"


def test_ccxt_adapter_rejects_unknown_exchange():
    module = SimpleNamespace(exchanges=["kraken"])
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        with pytest.raises(ValueError, match="unsupported CCXT exchange"):
            fetch_ccxt_spot_bars("unknown", "BTC/USD")


def test_ccxt_adapter_rejects_derivative_markets():
    module = _fake_ccxt_module(market={
        "symbol": "BTC/USD",
        "base": "BTC",
        "quote": "USD",
        "spot": False,
        "swap": True,
    })
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        with pytest.raises(ValueError, match="spot markets only"):
            fetch_ccxt_spot_bars("kraken", "BTC/USD")


def test_ccxt_adapter_rejects_emulated_ohlcv():
    module = _fake_ccxt_module(fetch_support="emulated")
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        with pytest.raises(ValueError, match="native public OHLCV"):
            fetch_ccxt_spot_bars("kraken", "BTC/USD")


def test_ccxt_adapter_rejects_unsupported_timeframe():
    module = _fake_ccxt_module()
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        with pytest.raises(ValueError, match="timeframe"):
            fetch_ccxt_spot_bars("kraken", "BTC/USD", timeframe="1w")


def test_ccxt_adapter_rejects_malformed_or_non_finite_candles():
    module = _fake_ccxt_module(candles=[[1797033600000, "90000", "NaN", "89000", "91000", "12.5"]])
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        with pytest.raises(ValueError, match="non-finite high"):
            fetch_ccxt_spot_bars("kraken", "BTC/USD")


def test_ccxt_adapter_rejects_invalid_request_arguments():
    module = _fake_ccxt_module()
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        with pytest.raises(ValueError, match="limit"):
            fetch_ccxt_spot_bars("kraken", "BTC/USD", limit=0)
        with pytest.raises(ValueError, match="timeout"):
            fetch_ccxt_spot_bars("kraken", "BTC/USD", timeout=0)



def test_ccxt_timeout_fails_closed_and_closes_exchange():
    state = {}

    class TimeoutExchange:
        def __init__(self, config):
            state["config"] = config
            self.has = {"fetchOHLCV": True}
            self.timeframes = {"1d": "1d"}
            self.markets = {
                "BTC/USD": {
                    "base": "BTC",
                    "quote": "USD",
                    "spot": True,
                }
            }

        def load_markets(self):
            return self.markets

        def fetch_ohlcv(self, symbol, timeframe, since, limit):
            raise TimeoutError("exchange request timed out")

        def close(self):
            state["closed"] = True

    module = SimpleNamespace(exchanges=["kraken"], kraken=TimeoutExchange)
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        with pytest.raises(RuntimeError, match="public OHLCV request failed"):
            fetch_ccxt_spot_bars("kraken", "BTC/USD")

    assert state["closed"] is True


def test_ccxt_market_metadata_failure_fails_closed_and_closes_exchange():
    state = {}

    class FailingExchange:
        def __init__(self, config):
            self.has = {"fetchOHLCV": True}
            self.timeframes = {"1d": "1d"}
            self.markets = {}

        def load_markets(self):
            raise TimeoutError("market metadata timed out")

        def close(self):
            state["closed"] = True

    module = SimpleNamespace(exchanges=["kraken"], kraken=FailingExchange)
    with patch("atlas_quant.data.ccxt_public.importlib.import_module", return_value=module):
        with pytest.raises(RuntimeError, match="could not load public markets"):
            fetch_ccxt_spot_bars("kraken", "BTC/USD")

    assert state["closed"] is True
