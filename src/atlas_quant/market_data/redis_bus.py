"""Redis Streams and bounded latest-value cache for shared live market data."""

from __future__ import annotations

from redis.asyncio import Redis
from redis.exceptions import RedisError

from atlas_quant.market_data.events import Exchange, EventType, MarketEvent


class MarketDataUnavailable(RuntimeError):
    """The shared market-data stream is not configured or cannot be read."""


def stream_key(exchange: Exchange) -> str:
    # One exchange-wide stream gives multi-symbol clients a single reconnect cursor.
    return f"atlas:market:v1:stream:{exchange}"


def snapshot_key(exchange: Exchange, symbol: str, event_type: EventType,
                 interval: str | None = None) -> str:
    suffix = interval or "none"
    return f"atlas:market:v1:snapshot:{exchange}:{symbol}:{event_type}:{suffix}"


def snapshot_ttl(event: MarketEvent) -> int:
    if event.event_type == "candle":
        return 180
    if event.event_type == "ticker":
        return 15
    if event.event_type == "book":
        return 8
    return 30


class RedisMarketDataBus:
    """Small Redis Streams adapter shared by the market worker, API and agent worker."""

    def __init__(self, client: Redis, *, max_stream_events: int = 50_000) -> None:
        if not isinstance(max_stream_events, int) or not 100 <= max_stream_events <= 100_000:
            raise ValueError("max_stream_events must be between 100 and 100000")
        self._client = client
        self._max_stream_events = max_stream_events

    @classmethod
    def from_url(cls, url: str, *, max_stream_events: int = 50_000) -> RedisMarketDataBus:
        if not isinstance(url, str) or not url.strip():
            raise ValueError("market-data Redis URL must not be empty")
        client = Redis.from_url(
            url.strip(),
            decode_responses=True,
            socket_connect_timeout=5,
            socket_timeout=5,
            health_check_interval=30,
        )
        return cls(client, max_stream_events=max_stream_events)

    async def ping(self) -> bool:
        try:
            return bool(await self._client.ping())
        except RedisError as exc:
            raise MarketDataUnavailable("shared market-data store is unavailable") from exc

    async def publish(self, event: MarketEvent) -> str:
        if not isinstance(event, MarketEvent):
            raise TypeError("event must be a MarketEvent")
        encoded = event.model_dump_json()
        try:
            async with self._client.pipeline(transaction=True) as pipeline:
                pipeline.xadd(
                    stream_key(event.exchange),
                    {"event": encoded},
                    maxlen=self._max_stream_events,
                    approximate=True,
                )
                pipeline.set(
                    snapshot_key(event.exchange, event.symbol, event.event_type, event.interval),
                    encoded,
                    ex=snapshot_ttl(event),
                )
                result = await pipeline.execute()
        except RedisError as exc:
            raise MarketDataUnavailable("could not publish shared market data") from exc
        return str(result[0])

    async def latest(self, exchange: Exchange, symbol: str, event_type: EventType,
                     interval: str | None = None) -> MarketEvent | None:
        try:
            encoded = await self._client.get(snapshot_key(exchange, symbol, event_type, interval))
        except RedisError as exc:
            raise MarketDataUnavailable("could not read shared market-data snapshot") from exc
        if encoded is None:
            return None
        try:
            return MarketEvent.model_validate_json(encoded)
        except ValueError as exc:
            raise MarketDataUnavailable("shared market-data snapshot is invalid") from exc

    async def latest_stream_id(self, exchange: Exchange) -> str:
        """Resolve a stable starting cursor before an SSE client begins blocking reads."""
        try:
            rows = await self._client.xrevrange(stream_key(exchange), max="+", min="-", count=1)
        except RedisError as exc:
            raise MarketDataUnavailable("could not inspect shared market-data stream") from exc
        return str(rows[0][0]) if rows else "0-0"

    async def read_events(self, exchange: Exchange, *, last_event_id: str = "0-0",
                          count: int = 100, block_ms: int = 1000) -> list[tuple[str, MarketEvent]]:
        if not isinstance(count, int) or not 1 <= count <= 500:
            raise ValueError("count must be between 1 and 500")
        if not isinstance(block_ms, int) or not 100 <= block_ms <= 10_000:
            raise ValueError("block_ms must be between 100 and 10000")
        try:
            rows = await self._client.xread(
                {stream_key(exchange): last_event_id},
                count=count,
                block=block_ms,
            )
        except RedisError as exc:
            raise MarketDataUnavailable("could not read shared market-data events") from exc
        events: list[tuple[str, MarketEvent]] = []
        for _, records in rows or []:
            for redis_id, fields in records:
                encoded = fields.get("event")
                if encoded is None:
                    continue
                try:
                    event = MarketEvent.model_validate_json(encoded)
                except ValueError as exc:
                    raise MarketDataUnavailable("shared market-data event is invalid") from exc
                events.append((str(redis_id), event))
        return events

    async def close(self) -> None:
        await self._client.aclose()
