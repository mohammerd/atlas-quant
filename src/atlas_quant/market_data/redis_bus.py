"""Redis Streams and shared latest snapshots for the market-data plane."""

from __future__ import annotations

from redis.asyncio import Redis
from redis.exceptions import RedisError

from atlas_quant.market_data.events import Exchange, MarketEvent


class MarketDataUnavailable(RuntimeError):
    """The shared market-data store is not configured or cannot be read."""


def stream_key(exchange: Exchange) -> str:
    return f"atlas:market:v1:stream:{exchange}"


def snapshot_hash_key(exchange: Exchange) -> str:
    return f"atlas:market:v1:snapshots:{exchange}"


class RedisMarketDataBus:
    """Publish one event per changed symbol and one hash update per exchange flush."""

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

    async def publish_exchange_batch(
        self,
        exchange: Exchange,
        events: list[MarketEvent],
    ) -> list[str]:
        """Append changed symbol events and refresh the exchange's symbol snapshot hash."""
        if not events:
            return []
        if len(events) > 20:
            raise ValueError("one market-data flush may contain at most 20 symbols")
        mapping: dict[str, str] = {}
        for event in events:
            if event.exchange != exchange or event.event_type != "market_snapshot":
                raise ValueError("market-data batch contains a mismatched exchange or event type")
            if event.symbol in mapping:
                raise ValueError("market-data batch contains duplicate symbols")
            mapping[event.symbol] = event.model_dump_json()

        try:
            async with self._client.pipeline(transaction=True) as pipeline:
                for encoded in mapping.values():
                    pipeline.xadd(
                        stream_key(exchange),
                        {"event": encoded},
                        maxlen=self._max_stream_events,
                        approximate=True,
                    )
                pipeline.hset(snapshot_hash_key(exchange), mapping=mapping)
                results = await pipeline.execute()
        except RedisError as exc:
            raise MarketDataUnavailable("could not publish shared market data") from exc
        return [str(item) for item in results[: len(mapping)]]

    async def latest(self, exchange: Exchange, symbol: str) -> MarketEvent | None:
        normalized = symbol.strip().upper()
        try:
            encoded = await self._client.hget(snapshot_hash_key(exchange), normalized)
        except RedisError as exc:
            raise MarketDataUnavailable("could not read shared market-data snapshot") from exc
        if encoded is None:
            return None
        try:
            return MarketEvent.model_validate_json(encoded)
        except ValueError as exc:
            raise MarketDataUnavailable("shared market-data snapshot is invalid") from exc

    async def latest_stream_id(self, exchange: Exchange) -> str:
        """Resolve a reconnect cursor before a client starts blocking reads."""
        try:
            rows = await self._client.xrevrange(stream_key(exchange), max="+", min="-", count=1)
        except RedisError as exc:
            raise MarketDataUnavailable("could not inspect shared market-data stream") from exc
        return str(rows[0][0]) if rows else "0-0"

    async def read_events(
        self,
        exchange: Exchange,
        *,
        last_event_id: str = "0-0",
        count: int = 100,
        block_ms: int = 1000,
    ) -> list[tuple[str, MarketEvent]]:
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
