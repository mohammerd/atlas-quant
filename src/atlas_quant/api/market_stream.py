"""Read-only API access to Atlas's shared, normalized public market feed."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from atlas_quant.market_data.events import Exchange
from atlas_quant.market_data.redis_bus import MarketDataUnavailable, RedisMarketDataBus

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/markets/shared", tags=["market-data"])
_SYMBOL = re.compile(r"^[A-Z0-9]{5,20}$")


def _bus(request: Request) -> RedisMarketDataBus:
    bus = getattr(request.app.state, "market_data_bus", None)
    required_methods = ("ping", "latest", "latest_with_id", "latest_stream_id", "read_events")
    if bus is None or any(not callable(getattr(bus, method, None)) for method in required_methods):
        raise HTTPException(
            status_code=503,
            detail={
                "status": "unavailable",
                "dependency": "shared_market_data",
                "reason": "not_configured",
            },
        )
    return bus


def _symbols(value: str) -> tuple[str, ...]:
    items = tuple(dict.fromkeys(part.strip().upper() for part in value.split(",") if part.strip()))
    if not items or len(items) > 20 or any(not _SYMBOL.fullmatch(item) for item in items):
        raise HTTPException(
            status_code=422,
            detail="request between 1 and 20 valid uppercase spot symbols",
        )
    return items


@router.get("/health")
async def shared_market_data_health(request: Request) -> dict[str, object]:
    """Report Redis connectivity without claiming that an exchange feed is fresh."""
    bus = _bus(request)
    try:
        await bus.ping()
    except MarketDataUnavailable as exc:
        logger.warning("Shared market-data store health check failed")
        raise HTTPException(
            status_code=503,
            detail={
                "status": "unavailable",
                "dependency": "shared_market_data",
                "reason": "store_unavailable",
            },
        ) from exc
    return {"status": "connected", "transport": "redis_streams"}


@router.get("/snapshot")
async def read_shared_market_snapshot(
    request: Request,
    exchange: Exchange = "binance",
    symbol: str = Query(default="BTCUSDT", min_length=5, max_length=20),
    max_age_seconds: int = Query(default=15, ge=1, le=300),
) -> dict[str, object]:
    """Return a coalesced ticker and 1m candle snapshot, failing closed when stale."""
    normalized = symbol.strip().upper()
    if not _SYMBOL.fullmatch(normalized):
        raise HTTPException(status_code=422, detail="symbol must be an uppercase spot pair")
    bus = _bus(request)
    try:
        snapshot = await bus.latest_with_id(exchange, normalized)
    except MarketDataUnavailable as exc:
        raise HTTPException(status_code=503, detail="shared market-data store unavailable") from exc
    if snapshot is None:
        raise HTTPException(status_code=503, detail="shared market-data snapshot not available")
    last_event_id, event = snapshot
    age_ms = max(0, int(time.time() * 1000) - event.received_at_ms)
    if age_ms > max_age_seconds * 1000:
        raise HTTPException(status_code=503, detail="shared market-data snapshot is stale")
    return {
        "event": event.model_dump(mode="json"),
        "age_ms": age_ms,
        "fresh": True,
        "last_event_id": last_event_id,
    }


@router.get("/stream")
async def stream_shared_market_events(
    request: Request,
    exchange: Exchange = "binance",
    symbols: str = Query(default="BTCUSDT", min_length=5, max_length=500),
    event_types: str = Query(default="market_snapshot", min_length=1, max_length=40),
    after_event_id: str | None = Query(default=None, min_length=3, max_length=32),
) -> StreamingResponse:
    """Stream coalesced symbol snapshots over SSE with Redis Streams reconnect cursors."""
    selected_symbols = set(_symbols(symbols))
    selected_types = {item.strip() for item in event_types.split(",") if item.strip()}
    if selected_types != {"market_snapshot"}:
        raise HTTPException(status_code=422, detail="event_types must be market_snapshot")
    bus = _bus(request)
    header_cursor = request.headers.get("last-event-id")
    query_cursor = after_event_id
    for cursor_value in (header_cursor, query_cursor):
        if cursor_value is not None and (
            len(cursor_value) > 32
            or not re.fullmatch(r"^[0-9]{1,20}-[0-9]{1,10}$", cursor_value)
        ):
            raise HTTPException(status_code=400, detail="Last-Event-ID is invalid")
    # On first connection, the cursor comes from the preceding snapshot read.
    # On automatic EventSource reconnects, the browser-supplied header wins.
    last_event_id = header_cursor or query_cursor

    async def generate() -> AsyncIterator[str]:
        cursor = last_event_id
        if not cursor:
            try:
                cursor = await bus.latest_stream_id(exchange)
            except MarketDataUnavailable:
                yield "event: feed_error\ndata: {\"reason\":\"store_unavailable\"}\n\n"
                return
        while not await request.is_disconnected():
            try:
                batch = await bus.read_events(
                    exchange,
                    last_event_id=cursor,
                    count=500,
                    block_ms=1000,
                )
            except MarketDataUnavailable:
                yield "event: feed_error\ndata: {\"reason\":\"store_unavailable\"}\n\n"
                return
            if not batch:
                yield ": keep-alive\n\n"
                continue
            for redis_id, event in batch:
                cursor = redis_id
                if event.symbol not in selected_symbols:
                    continue
                yield f"id: {redis_id}\nevent: market_snapshot\ndata: {event.model_dump_json()}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
