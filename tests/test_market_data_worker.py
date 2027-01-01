from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from atlas_quant.market_data.events import MarketEvent
from atlas_quant.market_data.worker import (
    MarketDataAggregator,
    MarketDataWorkerConfig,
    _handle_binance_message,
    _handle_bitget_message,
)


def test_market_event_normalizes_symbols_and_preserves_both_timestamps():
    event = MarketEvent(
        exchange="binance",
        symbol="btcusdt",
        event_type="market_snapshot",
        exchange_time_ms=1_800_000_000_000,
        received_at_ms=1_800_000_000_020,
        data={
            "ticker": {"last_price": 42000.0},
            "candle_1m": {"open": 41900.0, "close": 42000.0},
        },
    )

    assert event.symbol == "BTCUSDT"
    assert event.exchange_time_ms < event.received_at_ms
    assert event.schema_version == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"symbol": "BTC/USDT"},
        {"event_type": "account"},
        {"data": {"last_price": float("nan")}},
        {"data": {"candle_1m": {"close": 1.0}}},
    ],
)
def test_market_event_rejects_invalid_contract_fields(overrides):
    payload = {
        "exchange": "binance",
        "symbol": "BTCUSDT",
        "event_type": "market_snapshot",
        "exchange_time_ms": 1_800_000_000_000,
        "received_at_ms": 1_800_000_000_001,
        "data": {"ticker": {"last_price": 42000.0}},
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
    assert config.max_stream_events == 50_000

    with pytest.raises(ValueError, match="ATLAS_MARKET_DATA_REDIS_URL"):
        MarketDataWorkerConfig(redis_url="")


def test_binance_ticker_and_one_minute_candle_are_coalesced_into_one_snapshot():
    aggregator = MarketDataAggregator()
    now = 1_800_000_000_000
    ticker = {
        "stream": "btcusdt@ticker",
        "data": {
            "e": "24hrTicker",
            "E": now,
            "s": "BTCUSDT",
            "c": "42000.5",
            "P": "-1.25",
            "h": "43000",
            "l": "41000",
            "v": "123.4",
            "q": "5200000",
        },
    }
    candle = {
        "stream": "btcusdt@kline_1m",
        "data": {
            "e": "kline",
            "E": now + 5,
            "s": "BTCUSDT",
            "k": {
                "t": now - 60_000,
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

    asyncio.run(_handle_binance_message(aggregator, ticker, received_at_ms=now + 10))
    assert aggregator.build_batch("binance", now_ms=now + 20) == []
    asyncio.run(_handle_binance_message(aggregator, candle, received_at_ms=now + 30))

    batch = aggregator.build_batch("binance", now_ms=now + 40)
    assert len(batch) == 1
    event = batch[0]
    assert event.event_type == "market_snapshot"
    assert event.data["ticker"]["last_price"] == 42000.5
    assert event.data["ticker"]["change_24h_percent"] == -1.25
    assert event.data["candle_1m"]["closed"] is True
    assert event.data["candle_1m"]["quote_volume"] == 504000

    aggregator.mark_published(batch)
    assert aggregator.build_batch("binance", now_ms=now + 50) == []


def test_bitget_ticker_and_one_minute_candle_are_coalesced_into_one_snapshot():
    aggregator = MarketDataAggregator()
    now = 1_800_000_000_000
    ticker = {
        "action": "snapshot",
        "arg": {"instType": "SPOT", "channel": "ticker", "instId": "ETHUSDT"},
        "ts": str(now),
        "data": [{
            "lastPr": "2200",
            "change24h": "0.025",
            "high24h": "2250",
            "low24h": "2150",
            "baseVolume": "100",
            "quoteVolume": "220000",
            "bidPr": "2199.9",
            "askPr": "2200.1",
            "ts": str(now),
        }],
    }
    candle = {
        "action": "update",
        "arg": {"instType": "SPOT", "channel": "candle1m", "instId": "ETHUSDT"},
        "ts": str(now + 10),
        "data": [[str(now - 60_000), "2190", "2210", "2180", "2200", "25", "55000"]],
    }

    asyncio.run(_handle_bitget_message(aggregator, ticker, received_at_ms=now + 15))
    asyncio.run(_handle_bitget_message(aggregator, candle, received_at_ms=now + 20))

    batch = aggregator.build_batch("bitget", now_ms=now + 25)
    assert len(batch) == 1
    assert batch[0].data["ticker"]["change_24h_percent"] == 2.5
    assert batch[0].data["candle_1m"]["quote_volume"] == 55000


def test_aggregator_does_not_publish_snapshots_when_source_data_is_stale():
    aggregator = MarketDataAggregator(max_source_age_seconds=5)
    now = 1_800_000_000_000
    aggregator.update_ticker(
        "binance",
        "BTCUSDT",
        {"last_price": 42000.0},
        now,
        now,
    )
    aggregator.update_candle_1m(
        "binance",
        "BTCUSDT",
        {"open": 41900.0, "high": 42100.0, "low": 41800.0, "close": 42000.0},
        now,
        now,
    )

    assert aggregator.build_batch("binance", now_ms=now + 6000) == []


def test_new_market_updates_arriving_during_publish_remain_dirty_for_next_flush():
    aggregator = MarketDataAggregator()
    now = 1_800_000_000_000
    aggregator.update_ticker("binance", "BTCUSDT", {"last_price": 42000.0}, now, now)
    aggregator.update_candle_1m(
        "binance",
        "BTCUSDT",
        {"open": 41900.0, "high": 42100.0, "low": 41800.0, "close": 42000.0},
        now,
        now,
    )
    first_batch = aggregator.build_batch("binance", now_ms=now + 10)
    assert len(first_batch) == 1

    # A websocket message arrives while the Redis pipeline is awaiting its response.
    aggregator.update_ticker("binance", "BTCUSDT", {"last_price": 42010.0}, now + 20, now + 20)
    aggregator.mark_published(first_batch)

    second_batch = aggregator.build_batch("binance", now_ms=now + 30)
    assert len(second_batch) == 1
    assert second_batch[0].data["ticker"]["last_price"] == 42010.0



def test_market_data_worker_config_supports_restricted_free_tier_profile():
    config = MarketDataWorkerConfig(
        redis_url="rediss://cache.example.test:6379",
        symbols=("BTCUSDT",),
        exchanges=("binance",),
        max_stream_events=100,
        flush_interval_seconds=14,
        max_source_age_seconds=15,
    )

    assert config.symbols == ("BTCUSDT",)
    assert config.exchanges == ("binance",)
    assert config.max_stream_events == 100
    assert config.flush_interval_seconds == 14
    assert config.max_source_age_seconds == 15

    with pytest.raises(ValueError, match="flush_interval_seconds"):
        MarketDataWorkerConfig(
            redis_url="rediss://cache.example.test:6379",
            symbols=("BTCUSDT",),
            exchanges=("binance",),
            flush_interval_seconds=60.1,
        )



def test_aggregator_does_not_republish_stale_ticker_when_candle_keeps_updating():
    aggregator = MarketDataAggregator(max_source_age_seconds=15)
    now = 1_800_000_000_000
    aggregator.update_ticker(
        "binance",
        "BTCUSDT",
        {"last_price": 42000.0},
        now - 16_000,
        now - 16_000,
    )
    aggregator.update_candle_1m(
        "binance",
        "BTCUSDT",
        {"open": 41900.0, "high": 42100.0, "low": 41800.0, "close": 42000.0},
        now,
        now,
    )

    assert aggregator.build_batch("binance", now_ms=now) == []

    # A fresh ticker update restores eligibility without relabelling old input.
    aggregator.update_ticker(
        "binance",
        "BTCUSDT",
        {"last_price": 42010.0},
        now,
        now,
    )
    batch = aggregator.build_batch("binance", now_ms=now + 1)
    assert len(batch) == 1
    assert batch[0].data["ticker"]["last_price"] == 42010.0
