from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from atlas_quant.market_data.events import MarketEvent
from atlas_quant.market_data.worker import (
    MarketDataWorkerConfig,
    _publish_binance_message,
    _publish_bitget_message,
)


class FakeBus:
    def __init__(self) -> None:
        self.events = []

    async def publish(self, event):
        self.events.append(event)
        return str(len(self.events))


def test_market_event_normalizes_symbols_and_preserves_both_timestamps():
    event = MarketEvent(
        exchange="binance",
        symbol="btcusdt",
        event_type="ticker",
        exchange_time_ms=1_800_000_000_000,
        received_at_ms=1_800_000_000_020,
        data={"last_price": 42000.0},
    )

    assert event.symbol == "BTCUSDT"
    assert event.exchange_time_ms < event.received_at_ms
    assert event.schema_version == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"symbol": "BTC/USDT"},
        {"event_type": "account"},
        {"interval": "1w", "event_type": "candle"},
        {"data": {"last_price": float("nan")}},
    ],
)
def test_market_event_rejects_invalid_contract_fields(overrides):
    payload = {
        "exchange": "binance",
        "symbol": "BTCUSDT",
        "event_type": "ticker",
        "exchange_time_ms": 1_800_000_000_000,
        "received_at_ms": 1_800_000_000_001,
        "data": {"last_price": 42000.0},
    }
    payload.update(overrides)
    with pytest.raises(ValidationError):
        MarketEvent(**payload)


def test_market_data_worker_config_normalizes_symbols_and_checks_bounds():
    config = MarketDataWorkerConfig(
        redis_url="rediss://cache.example.test:6379",
        symbols=("btcusdt", "BTCUSDT", "ethusdt"),
        exchanges=("binance", "bitget"),
    )

    assert config.symbols == ("BTCUSDT", "ETHUSDT")
    assert config.max_stream_events == 10_000

    with pytest.raises(ValueError, match="ATLAS_MARKET_DATA_REDIS_URL"):
        MarketDataWorkerConfig(redis_url="")


def test_binance_ticker_message_becomes_normalized_shared_event():
    bus = FakeBus()
    payload = {
        "stream": "btcusdt@ticker",
        "data": {
            "e": "24hrTicker",
            "E": 1_800_000_000_000,
            "s": "BTCUSDT",
            "c": "42000.5",
            "P": "-1.25",
            "h": "43000",
            "l": "41000",
            "v": "123.4",
            "q": "5200000",
        },
    }

    asyncio.run(_publish_binance_message(bus, payload))

    assert len(bus.events) == 1
    event = bus.events[0]
    assert event.exchange == "binance"
    assert event.event_type == "ticker"
    assert event.data["last_price"] == 42000.5
    assert event.data["change_24h_percent"] == -1.25


def test_binance_candle_message_normalizes_interval_and_close_flag():
    bus = FakeBus()
    payload = {
        "stream": "btcusdt@kline_1m",
        "data": {
            "e": "kline",
            "E": 1_800_000_000_000,
            "s": "BTCUSDT",
            "k": {
                "t": 1_799_999_940_000,
                "i": "1m",
                "o": "42000",
                "h": "42100",
                "l": "41900",
                "c": "42050",
                "v": "12",
                "q": "504000",
                "x": True,
            },
        },
    }

    asyncio.run(_publish_binance_message(bus, payload))

    event = bus.events[0]
    assert event.event_type == "candle"
    assert event.interval == "1m"
    assert event.data["closed"] is True
    assert event.data["quote_volume"] == 504000


def test_bitget_ticker_and_candle_messages_share_normalized_event_contract():
    bus = FakeBus()
    ticker = {
        "action": "snapshot",
        "arg": {"instType": "SPOT", "channel": "ticker", "instId": "ETHUSDT"},
        "ts": "1800000000000",
        "data": [{
            "lastPr": "2200",
            "change24h": "0.025",
            "high24h": "2250",
            "low24h": "2150",
            "baseVolume": "100",
            "quoteVolume": "220000",
            "bidPr": "2199.9",
            "askPr": "2200.1",
            "ts": "1800000000000",
        }],
    }
    candle = {
        "action": "update",
        "arg": {"instType": "SPOT", "channel": "candle15", "instId": "ETHUSDT"},
        "ts": "1800000000000",
        "data": [["1799999100000", "2190", "2210", "2180", "2200", "25", "55000"]],
    }

    asyncio.run(_publish_bitget_message(bus, ticker))
    asyncio.run(_publish_bitget_message(bus, candle))

    assert len(bus.events) == 2
    assert bus.events[0].exchange == "bitget"
    assert bus.events[0].data["change_24h_percent"] == 2.5
    assert bus.events[1].event_type == "candle"
    assert bus.events[1].interval == "15m"
    assert bus.events[1].data["quote_volume"] == 55000
