import pytest
from fastapi.testclient import TestClient

from atlas_quant.api import markets
from atlas_quant.api.main import create_app
from atlas_quant.api.settings import Settings


@pytest.fixture
def client():
    app = create_app(Settings(environment="test"))
    with TestClient(app) as test_client:
        yield test_client


def test_binance_candles_endpoint_normalizes_real_ohlcv(monkeypatch, client):
    payload = [[
        1767571200000, "90000", "92000", "89000", "91000", "12.5",
        1767571259999, "1137500", 100, "6", "546000", "0",
    ]]
    monkeypatch.setattr(markets, "_read_json", lambda url, timeout=8.0: payload)

    response = client.get(
        "/api/v1/markets/candles",
        params={"exchange": "binance", "symbol": "BTCUSDT", "interval": "1m", "limit": 50},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["exchange"] == "binance"
    assert body["source"] == "binance_spot_public_api"
    assert body["candles"][0]["time"] == 1767571200
    assert body["candles"][0]["open"] == 90000
    assert body["candles"][0]["close"] == 91000
    assert body["candles"][0]["base_volume"] == 12.5
    # Binance field 6 is close time; quote asset volume is field 7.
    assert body["candles"][0]["quote_volume"] == 1137500


def test_bitget_candles_endpoint_normalizes_spot_ohlcv(monkeypatch, client):
    payload = {
        "code": "00000",
        "msg": "success",
        "data": [["1767571200000", "3000", "3100", "2900", "3050", "100", "305000"]],
    }
    requested_urls = []

    def fake_read_json(url, timeout=8.0):
        requested_urls.append(url)
        return payload

    monkeypatch.setattr(markets, "_read_json", fake_read_json)

    response = client.get(
        "/api/v1/markets/candles",
        params={"exchange": "bitget", "symbol": "ETHUSDT", "interval": "1m", "limit": 50},
    )

    assert response.status_code == 200
    assert "type=market" in requested_urls[0]
    body = response.json()
    assert body["exchange"] == "bitget"
    assert body["candles"][0]["close"] == 3050
    assert body["candles"][0]["base_volume"] == 100
    assert body["candles"][0]["quote_volume"] == 305000


def test_candles_reject_invalid_symbol_before_network(monkeypatch, client):
    def unexpected_request(*args, **kwargs):
        raise AssertionError("network should not be called for an invalid symbol")

    monkeypatch.setattr(markets, "_read_json", unexpected_request)
    response = client.get(
        "/api/v1/markets/candles",
        params={"exchange": "binance", "symbol": "../../secrets", "interval": "1m"},
    )
    assert response.status_code == 422


def test_candles_reject_inconsistent_ohlc(monkeypatch, client):
    payload = [[1767571200000, "90000", "88000", "89000", "91000", "12.5"]]
    monkeypatch.setattr(markets, "_read_json", lambda url, timeout=8.0: payload)
    response = client.get(
        "/api/v1/markets/candles",
        params={"exchange": "binance", "symbol": "BTCUSDT", "interval": "1m"},
    )
    assert response.status_code == 502
    assert "inconsistent OHLC" in response.json()["detail"]


def test_binance_tickers_endpoint_returns_requested_pairs(monkeypatch, client):
    payload = [
        {
            "symbol": "BTCUSDT", "lastPrice": "91000", "priceChangePercent": "2.5",
            "highPrice": "92000", "lowPrice": "88000", "volume": "100",
            "quoteVolume": "9000000",
        },
        {
            "symbol": "ETHUSDT", "lastPrice": "3050", "priceChangePercent": "-1.2",
            "highPrice": "3150", "lowPrice": "3000", "volume": "500",
            "quoteVolume": "1500000",
        },
    ]
    monkeypatch.setattr(markets, "_read_json", lambda url, timeout=8.0: payload)

    response = client.get(
        "/api/v1/markets/tickers",
        params={"exchange": "binance", "symbols": "BTCUSDT,ETHUSDT"},
    )

    assert response.status_code == 200
    tickers = response.json()["tickers"]
    assert [row["symbol"] for row in tickers] == ["BTCUSDT", "ETHUSDT"]
    assert tickers[0]["last_price"] == 91000
    assert tickers[0]["change_24h_percent"] == 2.5
    assert tickers[1]["change_24h_percent"] == -1.2


def test_bitget_tickers_normalize_fractional_percentage(monkeypatch, client):
    payload = {
        "code": "00000",
        "data": [{
            "symbol": "BTCUSDT", "lastPrice": "91000", "price24hPcnt": "0.025",
            "highPrice24h": "92000", "lowPrice24h": "88000", "volume24h": "100",
            "turnover24h": "9000000",
        }],
    }
    monkeypatch.setattr(markets, "_read_json", lambda url, timeout=8.0: payload)
    response = client.get(
        "/api/v1/markets/tickers",
        params={"exchange": "bitget", "symbols": "BTCUSDT"},
    )

    assert response.status_code == 200
    ticker = response.json()["tickers"][0]
    assert ticker["change_24h_percent"] == 2.5
    assert ticker["quote_volume_24h"] == 9000000


def test_tickers_reject_more_than_twenty_symbols(client):
    symbols = ",".join(f"COIN{index}USDT" for index in range(21))
    response = client.get("/api/v1/markets/tickers", params={"symbols": symbols})
    assert response.status_code == 422
