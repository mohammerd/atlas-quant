"""Long-running, coalesced Binance/Bitget public spot feed ingestor."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import websockets

from atlas_quant.market_data.events import Exchange, MarketEvent
from atlas_quant.market_data.redis_bus import MarketDataUnavailable, RedisMarketDataBus

logger = logging.getLogger(__name__)

_DEFAULT_SYMBOLS = (
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "ADAUSDT",
    "DOGEUSDT",
)


def _number(
    value: object,
    field_name: str,
    *,
    allow_zero: bool = False,
    allow_negative: bool = False,
) -> float:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"invalid {field_name}") from None
    if result != result or result in {float("inf"), float("-inf")}:
        raise ValueError(f"invalid {field_name}")
    if (result < 0 and not allow_negative) or (result == 0 and not allow_zero):
        raise ValueError(f"invalid {field_name}")
    return result


def _exchange_timestamp(value: object, fallback: int) -> int:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return fallback
    return parsed if parsed > 0 else fallback


@dataclass(frozen=True, slots=True)
class MarketDataWorkerConfig:
    redis_url: str
    symbols: tuple[str, ...] = _DEFAULT_SYMBOLS
    exchanges: tuple[Exchange, ...] = ("binance", "bitget")
    max_stream_events: int = 50_000
    reconnect_max_seconds: int = 30
    flush_interval_seconds: float = 1.0
    max_source_age_seconds: int = 15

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
        if not 0.25 <= self.flush_interval_seconds <= 60:
            raise ValueError("flush_interval_seconds must be between 0.25 and 60")
        if not 3 <= self.max_source_age_seconds <= 60:
            raise ValueError("max_source_age_seconds must be between 3 and 60")
        object.__setattr__(self, "symbols", normalized)
        object.__setattr__(self, "exchanges", tuple(dict.fromkeys(self.exchanges)))

    @classmethod
    def from_environment(cls) -> MarketDataWorkerConfig:
        symbols_raw = os.environ.get("ATLAS_MARKET_DATA_SYMBOLS", ",".join(_DEFAULT_SYMBOLS))
        exchanges_raw = os.environ.get("ATLAS_MARKET_DATA_EXCHANGES", "binance,bitget")
        try:
            max_events = int(os.environ.get("ATLAS_MARKET_DATA_MAX_STREAM_EVENTS", "50000"))
            reconnect_max = int(os.environ.get("ATLAS_MARKET_DATA_RECONNECT_MAX_SECONDS", "30"))
            flush_interval = float(os.environ.get("ATLAS_MARKET_DATA_FLUSH_INTERVAL_SECONDS", "1"))
            max_age = int(os.environ.get("ATLAS_MARKET_DATA_MAX_SOURCE_AGE_SECONDS", "15"))
        except ValueError as exc:
            raise ValueError("market-data worker numeric settings are invalid") from exc
        return cls(
            redis_url=os.environ.get("ATLAS_MARKET_DATA_REDIS_URL", "").strip(),
            symbols=tuple(item for item in symbols_raw.split(",") if item.strip()),
            exchanges=tuple(
                item.strip().lower()
                for item in exchanges_raw.split(",")
                if item.strip()
            ),  # type: ignore[arg-type]
            max_stream_events=max_events,
            reconnect_max_seconds=reconnect_max,
            flush_interval_seconds=flush_interval,
            max_source_age_seconds=max_age,
        )


@dataclass(slots=True)
class _SymbolState:
    ticker: dict[str, float] | None = None
    candle_1m: dict[str, float | int | bool] | None = None
    ticker_exchange_time_ms: int = 0
    candle_exchange_time_ms: int = 0
    ticker_received_at_ms: int = 0
    candle_received_at_ms: int = 0
    revision: int = 0
    dirty: bool = False


@dataclass(slots=True)
class MarketDataAggregator:
    """Coalesce two exchange channels into one symbol snapshot at a fixed cadence."""

    max_source_age_seconds: int = 15
    states: dict[tuple[Exchange, str], _SymbolState] = field(default_factory=dict)
    pending_revisions: dict[tuple[Exchange, str], int] = field(default_factory=dict)

    def _state(self, exchange: Exchange, symbol: str) -> _SymbolState:
        key = (exchange, symbol.strip().upper())
        if key not in self.states:
            self.states[key] = _SymbolState()
        return self.states[key]

    def update_ticker(
        self,
        exchange: Exchange,
        symbol: str,
        data: dict[str, float],
        exchange_time_ms: int,
        received_at_ms: int | None = None,
    ) -> None:
        received = received_at_ms or int(time.time() * 1000)
        state = self._state(exchange, symbol)
        state.ticker = dict(data)
        state.ticker_exchange_time_ms = exchange_time_ms
        state.ticker_received_at_ms = received
        state.revision += 1
        state.dirty = True

    def update_candle_1m(
        self,
        exchange: Exchange,
        symbol: str,
        data: dict[str, float | int | bool],
        exchange_time_ms: int,
        received_at_ms: int | None = None,
    ) -> None:
        received = received_at_ms or int(time.time() * 1000)
        state = self._state(exchange, symbol)
        state.candle_1m = dict(data)
        state.candle_exchange_time_ms = exchange_time_ms
        state.candle_received_at_ms = received
        state.revision += 1
        state.dirty = True

    def build_batch(
        self,
        exchange: Exchange,
        *,
        now_ms: int | None = None,
    ) -> list[MarketEvent]:
        now = now_ms or int(time.time() * 1000)
        max_age_ms = self.max_source_age_seconds * 1000
        result: list[MarketEvent] = []
        for (state_exchange, symbol), state in self.states.items():
            if state_exchange != exchange or not state.dirty:
                continue
            if state.ticker is None or state.candle_1m is None:
                continue
            if now - state.ticker_received_at_ms > max_age_ms:
                continue
            if now - state.candle_received_at_ms > max_age_ms:
                continue
            result.append(
                MarketEvent(
                    exchange=exchange,
                    symbol=symbol,
                    exchange_time_ms=max(
                        state.ticker_exchange_time_ms,
                        state.candle_exchange_time_ms,
                    ),
                    received_at_ms=now,
                    data={
                        "ticker": dict(state.ticker),
                        "candle_1m": dict(state.candle_1m),
                    },
                )
            )
            self.pending_revisions[(exchange, symbol)] = state.revision
        return result

    def mark_published(self, events: list[MarketEvent]) -> None:
        for event in events:
            key = (event.exchange, event.symbol)
            state = self.states.get(key)
            published_revision = self.pending_revisions.pop(key, None)
            if state is not None and published_revision == state.revision:
                state.dirty = False


async def _handle_binance_message(
    aggregator: MarketDataAggregator,
    envelope: object,
    *,
    received_at_ms: int | None = None,
) -> None:
    if not isinstance(envelope, dict):
        return
    payload = envelope.get("data", envelope)
    if not isinstance(payload, dict):
        return
    kind = payload.get("e")
    symbol = str(payload.get("s", "")).upper()
    if not symbol:
        return
    fallback = received_at_ms or int(time.time() * 1000)
    if kind == "24hrTicker":
        aggregator.update_ticker(
            "binance",
            symbol,
            {
                "last_price": _number(payload.get("c"), "last price"),
                "change_24h_percent": _number(
                    payload.get("P", 0),
                    "price change",
                    allow_zero=True,
                    allow_negative=True,
                ),
                "high_24h": _number(payload.get("h"), "24-hour high"),
                "low_24h": _number(payload.get("l"), "24-hour low"),
                "base_volume_24h": _number(payload.get("v"), "base volume", allow_zero=True),
                "quote_volume_24h": _number(payload.get("q"), "quote volume", allow_zero=True),
            },
            _exchange_timestamp(payload.get("E"), fallback),
            fallback,
        )
    elif kind == "kline":
        kline = payload.get("k")
        if not isinstance(kline, dict) or str(kline.get("i")) != "1m":
            return
        aggregator.update_candle_1m(
            "binance",
            symbol,
            {
                "open": _number(kline.get("o"), "candle open"),
                "high": _number(kline.get("h"), "candle high"),
                "low": _number(kline.get("l"), "candle low"),
                "close": _number(kline.get("c"), "candle close"),
                "base_volume": _number(kline.get("v"), "candle volume", allow_zero=True),
                "quote_volume": _number(kline.get("q"), "candle quote volume", allow_zero=True),
                "closed": bool(kline.get("x", False)),
                "start_time_ms": int(kline.get("t", 0)),
            },
            _exchange_timestamp(payload.get("E"), fallback),
            fallback,
        )


def _bitget_ticker_data(row: dict[str, Any]) -> dict[str, float]:
    return {
        "last_price": _number(row.get("lastPr"), "last price"),
        "change_24h_percent": _number(
            row.get("change24h", 0),
            "price change",
            allow_zero=True,
            allow_negative=True,
        ) * 100,
        "high_24h": _number(row.get("high24h"), "24-hour high"),
        "low_24h": _number(row.get("low24h"), "24-hour low"),
        "base_volume_24h": _number(row.get("baseVolume"), "base volume", allow_zero=True),
        "quote_volume_24h": _number(row.get("quoteVolume"), "quote volume", allow_zero=True),
        "best_bid": _number(row.get("bidPr"), "best bid"),
        "best_ask": _number(row.get("askPr"), "best ask"),
    }


async def _handle_bitget_message(
    aggregator: MarketDataAggregator,
    payload: object,
    *,
    received_at_ms: int | None = None,
) -> None:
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
    fallback = received_at_ms or int(time.time() * 1000)
    for row in rows:
        if channel == "ticker" and isinstance(row, dict):
            ts = _exchange_timestamp(row.get("ts", payload.get("ts")), fallback)
            aggregator.update_ticker("bitget", symbol, _bitget_ticker_data(row), ts, fallback)
        elif channel == "candle1m" and isinstance(row, list) and len(row) >= 7:
            start = int(row[0])
            aggregator.update_candle_1m(
                "bitget",
                symbol,
                {
                    "open": _number(row[1], "candle open"),
                    "high": _number(row[2], "candle high"),
                    "low": _number(row[3], "candle low"),
                    "close": _number(row[4], "candle close"),
                    "base_volume": _number(row[5], "candle volume", allow_zero=True),
                    "quote_volume": _number(row[6], "candle quote volume", allow_zero=True),
                    "closed": False,
                    "start_time_ms": start,
                },
                _exchange_timestamp(payload.get("ts"), fallback),
                fallback,
            )


async def _run_binance(
    aggregator: MarketDataAggregator,
    symbols: tuple[str, ...],
    reconnect_max_seconds: int,
) -> None:
    streams: list[str] = []
    for symbol in symbols:
        normalized = symbol.lower()
        streams.extend((f"{normalized}@ticker", f"{normalized}@kline_1m"))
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
                        await _handle_binance_message(aggregator, json.loads(raw))
                    except (KeyError, TypeError, ValueError, OverflowError):
                        logger.debug("Ignoring invalid Binance market event")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Binance market feed disconnected (%s); reconnecting", type(exc).__name__)
        await asyncio.sleep(backoff)
        backoff = min(reconnect_max_seconds, backoff * 2)


async def _bitget_heartbeat(socket: Any) -> None:
    while True:
        await asyncio.sleep(25)
        await socket.send("ping")


async def _run_bitget(
    aggregator: MarketDataAggregator,
    symbols: tuple[str, ...],
    reconnect_max_seconds: int,
) -> None:
    subscriptions: list[dict[str, str]] = []
    for symbol in symbols:
        subscriptions.extend(
            (
                {"instType": "SPOT", "channel": "ticker", "instId": symbol},
                {"instType": "SPOT", "channel": "candle1m", "instId": symbol},
            )
        )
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
                    await socket.send(
                        json.dumps({"op": "subscribe", "args": subscriptions[offset : offset + 15]})
                    )
                    await asyncio.sleep(0.12)
                heartbeat = asyncio.create_task(_bitget_heartbeat(socket))
                backoff = 1
                try:
                    async for raw in socket:
                        if raw == "pong":
                            continue
                        try:
                            await _handle_bitget_message(aggregator, json.loads(raw))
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


async def _flush_loop(
    aggregator: MarketDataAggregator,
    bus: RedisMarketDataBus,
    config: MarketDataWorkerConfig,
) -> None:
    while True:
        for exchange in config.exchanges:
            batch = aggregator.build_batch(exchange)
            if not batch:
                continue
            try:
                await bus.publish_exchange_batch(exchange, batch)
                aggregator.mark_published(batch)
                logger.info("Published %d shared %s market snapshots", len(batch), exchange)
            except MarketDataUnavailable:
                logger.exception("Could not publish %s market snapshots", exchange)
        await asyncio.sleep(config.flush_interval_seconds)


async def run_market_data_worker(
    config: MarketDataWorkerConfig,
    *,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Run public venue ingestion and one bounded coalescing flush loop.

    When a stop event is supplied, all websocket and flush tasks are cancelled
    before the Redis client is closed. This gives Vercel Daemons a clean
    shutdown path during deployment replacement or termination.
    """
    bus = RedisMarketDataBus.from_url(
        config.redis_url,
        max_stream_events=config.max_stream_events,
    )
    aggregator = MarketDataAggregator(max_source_age_seconds=config.max_source_age_seconds)
    tasks: list[asyncio.Task[None]] = []
    try:
        await bus.ping()
        logger.info("Connected to the shared market-data Redis bus")
        tasks.append(asyncio.create_task(_flush_loop(aggregator, bus, config)))
        if "binance" in config.exchanges:
            tasks.append(
                asyncio.create_task(
                    _run_binance(aggregator, config.symbols, config.reconnect_max_seconds)
                )
            )
        if "bitget" in config.exchanges:
            tasks.append(
                asyncio.create_task(
                    _run_bitget(aggregator, config.symbols, config.reconnect_max_seconds)
                )
            )
        try:
            if stop_event is None:
                await asyncio.gather(*tasks)
            else:
                await stop_event.wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await bus.close()
