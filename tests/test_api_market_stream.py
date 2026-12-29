from __future__ import annotations

import time

from fastapi.testclient import TestClient

from atlas_quant.api.main import create_app
from atlas_quant.api.settings import Settings
from atlas_quant.market_data.events import MarketEvent


class FakeMarketDataBus:
    def __init__(self, event: MarketEvent | None = None) -> None:
        self.event = event

    async def ping(self) -> bool:
        return True

    async def latest(self, exchange, symbol):
        if self.event is None:
            return None
        if self.event.exchange != exchange or self.event.symbol != symbol:
            return None
        return self.event

    async def latest_with_id(self, exchange, symbol):
        event = await self.latest(exchange, symbol)
        return ("12345-0", event) if event is not None else None

    async def latest_stream_id(self, exchange):
        return "1000-0"

    async def read_events(self, exchange, *, last_event_id="0-0", count=100, block_ms=1000):
        return []


def make_event(*, received_at_ms: int | None = None) -> MarketEvent:
    now = int(time.time() * 1000)
    return MarketEvent(
        exchange="binance",
        symbol="BTCUSDT",
        event_type="market_snapshot",
        exchange_time_ms=now - 20,
        received_at_ms=received_at_ms or now,
        data={
            "ticker": {
                "last_price": 42000.0,
                "change_24h_percent": 1.25,
                "high_24h": 43000.0,
                "low_24h": 41000.0,
                "base_volume_24h": 100.0,
                "quote_volume_24h": 4200000.0,
            },
            "candle_1m": {
                "start_time_ms": now - 60_000,
                "open": 41900.0,
                "high": 42100.0,
                "low": 41800.0,
                "close": 42000.0,
                "base_volume": 12.0,
                "quote_volume": 504000.0,
                "closed": False,
            },
        },
    )


def test_shared_market_health_is_explicitly_unavailable_without_redis():
    app = create_app(Settings(environment="test"))
    with TestClient(app) as client:
        response = client.get("/api/v1/markets/shared/health")

    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == "not_configured"


def test_shared_market_health_reports_redis_connectivity_not_feed_freshness():
    app = create_app(Settings(environment="test"))
    app.state.market_data_bus = FakeMarketDataBus()

    with TestClient(app) as client:
        response = client.get("/api/v1/markets/shared/health")

    assert response.status_code == 200
    assert response.json() == {"status": "connected", "transport": "redis_streams"}


def test_shared_snapshot_returns_coalesced_ticker_and_candle_with_age():
    app = create_app(Settings(environment="test"))
    app.state.market_data_bus = FakeMarketDataBus(make_event())

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/markets/shared/snapshot",
            params={"exchange": "binance", "symbol": "BTCUSDT"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["fresh"] is True
    assert payload["event"]["symbol"] == "BTCUSDT"
    assert payload["event"]["data"]["ticker"]["last_price"] == 42000.0
    assert payload["event"]["data"]["candle_1m"]["close"] == 42000.0
    assert payload["last_event_id"] == "12345-0"
    assert payload["age_ms"] >= 0


def test_shared_snapshot_fails_closed_when_event_is_stale():
    stale = int(time.time() * 1000) - 60_000
    app = create_app(Settings(environment="test"))
    app.state.market_data_bus = FakeMarketDataBus(make_event(received_at_ms=stale))

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/markets/shared/snapshot",
            params={"exchange": "binance", "symbol": "BTCUSDT"},
        )

    assert response.status_code == 503
    assert "stale" in response.json()["detail"]


def test_shared_stream_rejects_malformed_last_event_id_before_opening_stream():
    app = create_app(Settings(environment="test"))
    app.state.market_data_bus = FakeMarketDataBus()

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/markets/shared/stream?exchange=binance&symbols=BTCUSDT",
            headers={"Last-Event-ID": "not-a-redis-stream-id"},
        )

    assert response.status_code == 400
