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

    async def latest(self, exchange, symbol, event_type, interval=None):
        if self.event is None:
            return None
        if (
            self.event.exchange != exchange
            or self.event.symbol != symbol
            or self.event.event_type != event_type
            or self.event.interval != interval
        ):
            return None
        return self.event

    async def latest_stream_id(self, exchange):
        return "1000-0"

    async def read_events(self, exchange, *, last_event_id="0-0", count=100, block_ms=1000):
        return []


def make_event(*, received_at_ms: int | None = None) -> MarketEvent:
    now = int(time.time() * 1000)
    return MarketEvent(
        exchange="binance",
        symbol="BTCUSDT",
        event_type="ticker",
        exchange_time_ms=now - 20,
        received_at_ms=received_at_ms or now,
        data={"last_price": 42000.0},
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


def test_shared_snapshot_returns_event_with_age_and_freshness():
    app = create_app(Settings(environment="test"))
    app.state.market_data_bus = FakeMarketDataBus(make_event())

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/markets/shared/snapshot",
            params={"exchange": "binance", "symbol": "BTCUSDT", "event_type": "ticker"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["fresh"] is True
    assert payload["event"]["symbol"] == "BTCUSDT"
    assert payload["event"]["data"]["last_price"] == 42000.0
    assert payload["age_ms"] >= 0


def test_shared_snapshot_fails_closed_when_event_is_stale():
    stale = int(time.time() * 1000) - 60_000
    app = create_app(Settings(environment="test"))
    app.state.market_data_bus = FakeMarketDataBus(make_event(received_at_ms=stale))

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/markets/shared/snapshot",
            params={"exchange": "binance", "symbol": "BTCUSDT", "event_type": "ticker"},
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
