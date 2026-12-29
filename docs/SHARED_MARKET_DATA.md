# Shared live market-data plane

This document describes the first shared market-data service. The goal is one trusted, normalized feed for the Markets terminal, Atlas agent workers, strategies and (later) execution-risk services. The browser and each agent must not open separate exchange sockets.

## V1 scope

The first worker subscribes to public spot-market data from Binance and Bitget for a configured symbol universe. It publishes:

- 24-hour ticker snapshots
- Incremental OHLCV candle updates for 1m, 5m, 15m, 30m, 1h, 4h, 6h, 12h and 1d

The normalized contract includes the exchange, symbol, event type, optional candle interval, exchange timestamp, host receive timestamp, event ID and event data. The feed uses public market endpoints only. It does not need a Binance or Bitget API key and cannot read private balances or submit orders.

Trade-by-trade events and order-book depth are intentionally not included in this first implementation. They need separate normalization, sequencing and integrity checks before strategies or risk controls can treat them as execution-grade inputs.

## Components and data flow

1. `atlas-market-data-worker` maintains the public Binance and Bitget WebSocket connections, reconnects with bounded exponential backoff and normalizes exchange messages.
2. Redis Streams stores a bounded exchange-wide event stream for replay/reconnect. The latest ticker/candle snapshot is stored separately with a short TTL.
3. The FastAPI backend exposes `GET /api/v1/markets/shared/health`, `GET /api/v1/markets/shared/snapshot`, and `GET /api/v1/markets/shared/stream` (SSE).
4. The Next.js Markets terminal consumes the same SSE stream after the shared endpoint is provisioned. Historical chart backfill remains on the existing REST candle API.
5. Agent workers use read-only `market.data.live_snapshot` and `market.data.recent_events` tools. They cannot publish events, change the symbol universe, access Redis credentials through prompts, or access broker tools.

The health endpoint checks Redis connectivity only. It does not claim that a venue feed is active or fresh. Snapshot reads have a separate maximum-age check and fail closed when an event is missing or stale.

## Configuration

Use one private Redis-compatible service accessible from both the API and long-running workers. Store its URL as a Vercel secret or the equivalent secret in the selected worker host:

```dotenv
ATLAS_MARKET_DATA_REDIS_URL=rediss://<private-redis-endpoint>
ATLAS_MARKET_DATA_SYMBOLS=BTCUSDT,ETHUSDT,BNBUSDT,SOLUSDT,XRPUSDT,ADAUSDT,DOGEUSDT
ATLAS_MARKET_DATA_EXCHANGES=binance,bitget
ATLAS_MARKET_DATA_MAX_STREAM_EVENTS=50000
ATLAS_MARKET_DATA_RECONNECT_MAX_SECONDS=30
```

The same Redis URL must be configured on:
- the FastAPI API deployment (so REST snapshots and SSE read the stream)
- the separate market-data worker (so exchange events are published)
- the agent worker (so specialist tools read the same snapshots/events)

Do not commit this URL to the repository or expose it to the browser. The API uses it only server-side. The public exchange WebSocket endpoints do not require exchange API credentials.

Start the worker on a long-running process host with Python 3.12 and the API extra installed:

```bash
python -m pip install -e ".[api]"
atlas-market-data-worker
```

The worker is not a Vercel serverless function. Run it as a continuously supervised background process with restart-on-failure, restricted outbound network access to the two public WebSocket endpoints, and private access to Redis. Begin with the default seven-symbol universe and a single process.

## Browser contract

The SSE endpoint accepts:
- `exchange=binance|bitget`
- `symbols=BTCUSDT,ETHUSDT` (1–20 symbols)
- `event_types=ticker,candle`

Each frame uses the Redis stream ID as the SSE `id`, the normalized event type as the SSE event name, and a JSON `MarketEvent` as its data. The browser's `EventSource` reconnects with `Last-Event-ID`. Malformed cursors are rejected. Event consumers must still check the receive timestamp and show a stale/disconnected state rather than holding an old price out as live.

Historical candles continue to load via `GET /api/v1/markets/candles`; they are a backfill, not the live event bus.

## Operational limits and next phases

- Redis stream retention is bounded (default maximum approximately 50,000 events per exchange stream). It is for short replay/reconnect and operational buffering, not archival market history.
- Latest ticker snapshots expire after 15 seconds; candle snapshots after 180 seconds. API snapshot calls apply an explicit age limit.
- Feed health, receive lag, exchange event time, reconnect count and missing-symbol monitoring need to be wired into service metrics before unattended strategy use.
- Redis must be private and protected by TLS and credentials. Do not use a public unauthenticated Redis endpoint.
- Realtime strategy/risk consumers must receive exactly the same event contract, record input event IDs and timestamps, and reject stale/missing updates.
- Add trade/depth event support only after sequence numbers, gap detection, snapshot reconciliation and exchange-specific rate limits are tested.
- Public-market feed availability does not authenticate user account ownership, order status, balances or fills. Private-account updates remain a separate authenticated integration.
