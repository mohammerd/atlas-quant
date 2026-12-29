"""Long-running Binance/Bitget public spot feed ingestor."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import websockets

from atlas_quant.market_data.events import Exchange, MarketEvent
from atlas_quant.market_data.redis_bus import RedisMarketDataBus

logger = logging.getLogger(__name__)

_DEFAULT_SYMBOLS = (
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT"
)
_INTERVALS = ("1m", "5m", "15m", "30m", "1h", "4h", "6h", "12h", "1d")
_BITGET_INTERVALS = {
    "1m": "candle1m",
    "5m": "candle5m",
    "15m": "candle15",
    "30m": "candle30m",
    "1h": "candle1H",
    "4h": "candle4H",
    "6h": "candle6H",
    "12h": "candle12H",
    "1d": "candle1D",
}


def _positive_number(value: object, field: str) -> float:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"invalid {field}") from None
    if result <= 0 or not result < float("inf"):
        raise ValueError(f"invalid {field}")
    return result


def _nonnegative_number(value: object, field: str) -> float:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"invalid {field}") from None
    if result < 0 or not result < float("inf"):
        raise ValueError(f"invalid {field}")
    return result


@dataclass(frozen=True, slots=True)
class MarketDataWorkerConfig:
    redis_url: str
    symbols: tuple[str, ...] = _DEFAULT_SYMBOLS
    exchanges: tuple[Exchange, ...] = ("binance", "bitget")
    max_stream_events: int = 10_000
    reconnect_max_seconds: int = 30

    def __post_init__(self) -> None:
        if not self.redis_url.strip():
            raise ValueError("ATLAS_MARKET_DATA_REDIS_URL is required")
        if not self.symbols or len(self.symbols) > 20:
            raise ValueError("market-data worker must subscribe to 1-20 symbols")
        normalized = tuple(dict.fromkeys(symbol.strip().upper() for symbol in self.symbols))
        if any(not symbol.isalnum() or not 5 <= len(symbol) <= 20 for symbol in normalized):
            raise ValueError("market-data symbols must be uppercase spot pairs")
        if not self.exchanges or any(item not in {"binance", "bitget"} for item in self.exchanges):
            raise ValueError("exchanges must include binance, bitget or both")
        if not 100 <= self.max_stream_events <= 100_000:
            raise ValueError("max_stream_events must be between 100 and 100000")
        if not 1 <= self.reconnect_max_seconds <= 120:
            raise ValueError("reconnect_max_seconds must be between 1 and 120")
        object.__setattr__(self, "symbols", normalized)
        object.__setattr__(self, "exchanges", tuple(dict.fromkeys(self.exchanges)))

    @classmethod
    def from_environment(cls) -> MarketDataWorkerConfig:
        redis_url = os.environ.get("ATLAS_MARKET_DATA_REDIS_URL", "").strip()
        symbols_raw = os.environ.get("ATLAS_MARKET_DATA_SYMBOLS", ",".join(_DEFAULT_SYMBOLS))
        exchanges_raw = os.environ.get("ATLAS_MARKET_DATA_EXCHANGES", "binance,bitget")
        try:
            max_events = int(os.environ.get("ATLAS_MARKET_DATA_MAX_STREAM_EVENTS", "10000"))
            reconnect_max = int(os.environ.get("ATLAS_MARKET_DATA_RECONNECT_MAX_SECONDS", "30"))
        except ValueError as exc:
            raise ValueError("market-data worker integer settings are invalid") from exc
        return cls(
            redis_url=redis_url,
            symbols=tuple(item for item in symbols_raw.split(",") if item.strip()),
            exchanges=tuple(item.strip().lower() for item in exchanges_raw.split(",") if item.strip()),  # type: ignore[arg-type]
            max_stream_events=max_events,
            reconnect_max_seconds=reconnect_max,
        )


def _event(
    exchange: Exchange,
    symbol: str,
    event_type: str,
    exchange_time_ms: object,
    data: dict[str, object],
    *,
    interval: str | None = None,
) -> MarketEvent:
    timestamp = int(exchange_time_ms) if exchange_time_ms is not None else 0
    return MarketEvent(
        exchange=exchange,
        symbol=symbol,
        event_type=event_type,  # type: ignore[arg-type]
        interval=interval,
        exchange_time_ms=timestamp if timestamp > 0 else int(time.time() * 1000),
        received_at_ms=int(time.time() * 1000),
        data=data,  # type: ignore[arg-type]
    )


async def _publish_binance_message(bus: RedisMarketDataBus, envelope: object) -> None:
    if not isinstance(envelope, dict):
        return
    payload = envelope.get("data", envelope)
    if not isinstance(payload, dict):
        return
    event_type = payload.get("e")
    symbol = str(payload.get("s", "")).upper()
    if not symbol:
        return
    if event_type == "24hrTicker":
        data = {
            "last_price": _positive_number(payload.get("c"), "last price"),
            "change_24h_percent": float(payload.get("P", 0)),
            "high_24h": _positive_number(payload.get("h"), "24-hour high"),
            "low_24h": _positive_number(payload.get("l"), "24-hour low"),
            "base_volume_24h": _nonnegative_number(payload.get("v"), "base volume"),
            "quote_volume_24h": _nonnegative_number(payload.get("q"), "quote volume"),
        }
        await bus.publish(_event("binance", symbol, "ticker", payload.get("E"), data))
        return
    if event_type == "kline":
        kline = payload.get("k")
        if not isinstance(kline, dict):
            return
        interval = str(kline.get("i", ""))
        data = {
            "open": _positive_number(kline.get("o"), "candle open"),
            "high": _positive_number(kline.get("h"), "candle high"),
            "low": _positive_number(kline.get("l"), "candle low"),
            "close": _positive_number(kline.get("c"), "candle close"),
            "base_volume": _nonnegative_number(kline.get("v"), "candle volume"),
            "quote_volume": _nonnegative_number(kline.get("q"), "candle quote volume"),
            "closed": bool(kline.get("x", False)),
            "start_time_ms": int(kline.get("t", 0)),
        }
        await bus.publish(
            _event("binance", symbol, "candle", payload.get("E"), data, interval=interval)
        )


async def _run_binance(
    bus: RedisMarketDataBus,
    symbols: tuple[str, ...],
    reconnect_max_seconds: int,
) -> None:
    streams: list[str] = []
    for symbol in symbols:
        normalized = symbol.lower()
        streams.append(f"{normalized}@ticker")
        streams.extend(f"{normalized}@kline_{interval}" for interval in _INTERVALS)
    query = urlencode({"streams": "/".join(streams)})
    url = f"wss://stream.binance.com:9443/stream?{query}"
    backoff = 1
    while True:
        try:
            logger.info("Connecting shared Binance Spot feed for %d symbols", len(symbols))
            async with websockets.connect(
                url,
                ping_interval=20,
                ping_timeout=20,
                close_timeout=5,
                max_size=2_000_000,
            ) as socket:
                backoff = 1
                async for raw in socket:
                    try:
                        await _publish_binance_message(bus, json.loads(raw))
                    except (KeyError, TypeError, ValueError, OverflowError):
                        logger.debug("Ignoring invalid Binance market event")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Binance market feed disconnected (%s); reconnecting", type(exc).__name__)
        await asyncio.sleep(backoff)
        backoff = min(reconnect_max_seconds, backoff * 2)


def _bitget_subscription_args(symbols: tuple[str, ...]) -> list[dict[str, str]]:
    subscriptions: list[dict[str, str]] = []
    for symbol in symbols:
        subscriptions.append({"instType": "SPOT", "channel": "ticker", "instId": symbol})
        subscriptions.extend(
            {"instType": "SPOT", "channel": channel, "instId": symbol}
            for channel in _BITGET_INTERVALS.values()
        )
    return subscriptions


async def _bitget_heartbeat(socket: Any) -> None:
    while True:
        await asyncio.sleep(25)
        await socket.send("ping")


async def _publish_bitget_message(bus: RedisMarketDataBus, payload: object) -> None:
    if not isinstance(payload, dict) or payload.get("action") not in {"snapshot", "update", None}:
        return
    argument = payload.get("arg")
    rows = payload.get("data")
    if not isinstance(argument, dict) or not isinstance(rows, list):
        return
    channel = str(argument.get("channel", ""))
    symbol = str(argument.get("instId", "")).upper()
    if not symbol:
        return
    for row in rows:
        if channel == "ticker" and isinstance(row, dict):
            data = {
                "last_price": _positive_number(row.get("lastPr"), "last price"),
                "change_24h_percent": float(row.get("change24h", 0)) * 100,
                "high_24h": _positive_number(row.get("high24h"), "24-hour high"),
                "low_24h": _positive_number(row.get("low24h"), "24-hour low"),
                "base_volume_24h": _nonnegative_number(row.get("baseVolume"), "base volume"),
                "quote_volume_24h": _nonnegative_number(row.get("quoteVolume"), "quote volume"),
                "best_bid": _positive_number(row.get("bidPr"), "best bid"),
                "best_ask": _positive_number(row.get("askPr"), "best ask"),
            }
            await bus.publish(_event("bitget", symbol, "ticker", row.get("ts", payload.get("ts")), data))
        elif channel.startswith("candle") and isinstance(row, list) and len(row) >= 7:
            interval = next(
                (key for key, value in _BITGET_INTERVALS.items() if value == channel),
                None,
            )
            if interval is None:
                continue
            candle_start = int(row[0])
            data = {
                "open": _positive_number(row[1], "candle open"),
                "high": _positive_number(row[2], "candle high"),
                "low": _positive_number(row[3], "candle low"),
                "close": _positive_number(row[4], "candle close"),
                "base_volume": _nonnegative_number(row[5], "candle volume"),
                "quote_volume": _nonnegative_number(row[6], "candle quote volume"),
                "closed": False,
                "start_time_ms": candle_start,
            }
            await bus.publish(
                _event("bitget", symbol, "candle", payload.get("ts", candle_start), data, interval=interval)
            )


async def _run_bitget(
    bus: RedisMarketDataBus,
    symbols: tuple[str, ...],
    reconnect_max_seconds: int,
) -> None:
    subscriptions = _bitget_subscription_args(symbols)
    backoff = 1
    while True:
        try:
            logger.info("Connecting shared Bitget Spot feed for %d symbols", len(symbols))
            async with websockets.connect(
                "wss://ws.bitget.com/v2/ws/public",
                ping_interval=None,
                close_timeout=5,
                max_size=2_000_000,
            ) as socket:
                for offset in range(0, len(subscriptions), 15):
                    await socket.send(json.dumps({
                        "op": "subscribe",
                        "args": subscriptions[offset : offset + 15],
                    }))
                    await asyncio.sleep(0.12)
                heartbeat = asyncio.create_task(_bitget_heartbeat(socket))
                backoff = 1
                try:
                    async for raw in socket:
                        if raw == "pong":
                            continue
                        try:
                            await _publish_bitget_message(bus, json.loads(raw))
                        except (KeyError, TypeError, ValueError, OverflowError):
                            logger.debug("Ignoring invalid Bitget market event")
                finally:
                    heartbeat.cancel()
                    await asyncio.gather(heartbeat, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Bitget market feed disconnected (%s); reconnecting", type(exc).__name__)
        await asyncio.sleep(backoff)
        backoff = min(reconnect_max_seconds, backoff * 2)


async def run_market_data_worker(config: MarketDataWorkerConfig) -> None:
    """Run the configured exchange feeds until the process is stopped."""
    bus = RedisMarketDataBus.from_url(
        config.redis_url,
        max_stream_events=config.max_stream_events,
    )
    try:
        await bus.ping()
        tasks: list[asyncio.Task[None]] = []
        if "binance" in config.exchanges:
            tasks.append(asyncio.create_task(
                _run_binance(bus, config.symbols, config.reconnect_max_seconds)
            ))
        if "bitget" in config.exchanges:
            tasks.append(asyncio.create_task(
                _run_bitget(bus, config.symbols, config.reconnect_max_seconds)
            ))
        await asyncio.gather(*tasks)
    finally:
        await bus.close()
