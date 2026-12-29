"""Synchronous, read-only market-data client for agent tool handlers."""

from __future__ import annotations

import time

from redis import Redis
from redis.exceptions import RedisError

from atlas_quant.market_data.events import Exchange, MarketEvent
from atlas_quant.market_data.redis_bus import (
    MarketDataUnavailable,
    snapshot_hash_key,
    stream_key,
)


class MarketDataSnapshotClient:
    """Expose only fresh symbol snapshots and recent exchange events."""

    def __init__(
        self,
        redis_url: str,
        *,
        max_snapshot_age_seconds: int = 15,
        max_history_events: int = 50_000,
    ) -> None:
        if not isinstance(redis_url, str) or not redis_url.strip():
            raise ValueError("market-data Redis URL must not be empty")
        if not isinstance(max_snapshot_age_seconds, int) or not 1 <= max_snapshot_age_seconds <= 300:
            raise ValueError("max_snapshot_age_seconds must be between 1 and 300")
        if not isinstance(max_history_events, int) or not 100 <= max_history_events <= 100_000:
            raise ValueError("max_history_events must be between 100 and 100000")
        self._redis = Redis.from_url(
            redis_url.strip(),
            decode_responses=True,
            socket_connect_timeout=5,
            socket_timeout=5,
            health_check_interval=30,
        )
        self._max_age_ms = max_snapshot_age_seconds * 1000
        self._max_history_events = max_history_events

    def snapshot(self, exchange: Exchange, symbol: str) -> dict[str, object]:
        normalized = symbol.strip().upper()
        try:
            encoded = self._redis.hget(snapshot_hash_key(exchange), normalized)
        except RedisError as exc:
            raise MarketDataUnavailable("shared market-data store is unavailable") from exc
        if encoded is None:
            raise LookupError("no shared market-data snapshot is available for this instrument")
        try:
            event = MarketEvent.model_validate_json(encoded)
        except ValueError as exc:
            raise MarketDataUnavailable("shared market-data snapshot is invalid") from exc
        age_ms = max(0, int(time.time() * 1000) - event.received_at_ms)
        if age_ms > self._max_age_ms:
            raise MarketDataUnavailable("shared market-data snapshot is stale")
        return {
            "event": event.model_dump(mode="json"),
            "age_ms": age_ms,
            "fresh": True,
        }

    def recent_events(
        self,
        exchange: Exchange,
        symbol: str,
        *,
        limit: int = 20,
    ) -> dict[str, object]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        normalized = symbol.strip().upper()
        try:
            rows = self._redis.xrevrange(
                stream_key(exchange),
                max="+",
                min="-",
                count=min(self._max_history_events, max(100, limit * 100)),
            )
        except RedisError as exc:
            raise MarketDataUnavailable("shared market-data history is unavailable") from exc
        events: list[dict[str, object]] = []
        for _, fields in rows:
            encoded = fields.get("event")
            if encoded is None:
                continue
            try:
                event = MarketEvent.model_validate_json(encoded)
            except ValueError as exc:
                raise MarketDataUnavailable("shared market-data history contains an invalid event") from exc
            if event.symbol != normalized:
                continue
            events.append(event.model_dump(mode="json"))
            if len(events) == limit:
                break
        return {"exchange": exchange, "symbol": normalized, "events": events}

    def close(self) -> None:
        self._redis.close()
