# Shared live market-data plane

Atlas uses one normalized public market-data plane for the Markets terminal, specialist agents, strategies and (later) execution-risk services. The browser and agents do not open separate exchange sockets.

## V1 scope

The first worker subscribes to public Spot tickers and **1-minute candles only** from Binance and Bitget for a configured symbol universe. It coalesces both channels into one event per symbol per flush:

```json
{
  "schema_version": 1,
  "exchange": "binance",
  "symbol": "BTCUSDT",
  "event_type": "market_snapshot",
  "exchange_time_ms": 1800000000000,
  "received_at_ms": 1800000000100,
  "data": {
    "ticker": { "last_price": 42000.5, "change_24h_percent": 1.2 },
    "candle_1m": { "start_time_ms": 1799999940000, "open": 41900, "high": 42100, "low": 41800, "close": 42000 }
  }
}
```

The browser derives larger chart intervals (5m, 15m, 30m, 1h, 4h, 6h, 12h and 1d) by aggregating the 1-minute updates. Historical chart bars continue to come from the REST candle API. This avoids subscribing to nine separate candle channels for every instrument.

The feed uses public market endpoints only. It does not need a Binance or Bitget API key and cannot read private balances or submit orders. Trade-by-trade data and order-book depth are excluded; they need independent sequencing, gap detection and snapshot reconciliation before strategies or risk controls can treat them as trusted inputs.

## Components and data flow

1. `atlas-market-data-worker` maintains one public ticker and one 1-minute candle subscription per symbol for each configured venue. It reconnects with bounded exponential backoff.
2. An in-memory coalescer combines the latest ticker and 1-minute candle for a symbol, then flushes changed symbols once per second.
3. Redis Streams retains a bounded exchange-wide event history for SSE reconnects. A compact Redis hash stores only the latest stream ID per exchange/symbol; snapshot reads use that pointer to fetch the exact event from the stream. Each flush appends one stream entry per changed symbol, then writes all latest IDs in one hash update. The full payload is stored only once.
4. FastAPI exposes `GET /api/v1/markets/shared/health`, `GET /api/v1/markets/shared/snapshot`, and `GET /api/v1/markets/shared/stream` (SSE).
5. The Next.js Markets terminal consumes the shared SSE stream when a fresh snapshot is available. It retains direct public exchange WebSockets as a temporary fallback until the shared infrastructure is provisioned. REST candle history remains the backfill.
6. Agent workers use read-only `market.data.live_snapshot` and `market.data.recent_events` tools backed by the same Redis hashes/streams. Agent prompts cannot supply Redis URLs or change the symbol universe.

The health endpoint checks Redis connectivity only. It does not claim that a venue feed is active or fresh. Snapshot reads enforce a maximum age and fail closed when an event is missing or stale.

## Redis usage and operating estimate

With seven symbols and both exchanges enabled, the worker flushes at most seven stream entries plus one hash update per exchange per second. That is an upper bound of roughly 16 Redis write commands/second (about 41.5 million/month) before API reads and SSE consumers. A snapshot lookup is two read commands (hash pointer + exact stream entry); its large event payload is not duplicated in Redis storage or write bandwidth. Upstream message rate does not multiply Redis writes because messages are coalesced per symbol per flush.

The stream is bounded to 50,000 events per exchange by default. At seven events per second per exchange, this is a short replay window rather than archival storage. Payload sizes, concurrent SSE clients and total bandwidth must be measured after deployment. Start with a fixed low-cost Redis plan that can cover the projected command rate and bandwidth; do not use a 500K-command/month free tier for an always-on feed. Do not enable paid resources until the owner approves the specific service and plan.

## Configuration

Use one private TLS-enabled Redis-compatible service accessible from both the API and long-running workers. Store its URL as a secret:

```dotenv
ATLAS_MARKET_DATA_REDIS_URL=rediss://<private-redis-endpoint>
ATLAS_MARKET_DATA_SYMBOLS=BTCUSDT,ETHUSDT,BNBUSDT,SOLUSDT,XRPUSDT,ADAUSDT,DOGEUSDT
ATLAS_MARKET_DATA_EXCHANGES=binance,bitget
ATLAS_MARKET_DATA_MAX_STREAM_EVENTS=50000
ATLAS_MARKET_DATA_RECONNECT_MAX_SECONDS=30
ATLAS_MARKET_DATA_FLUSH_INTERVAL_SECONDS=1
ATLAS_MARKET_DATA_MAX_SOURCE_AGE_SECONDS=15
```

The same Redis URL must be configured on:
- the FastAPI API deployment, so snapshot and SSE routes read the shared feed;
- the separate market-data worker, so exchange events are published;
- the agent worker, so specialist tools read the same snapshots and replay stream.

Do not commit this URL or expose it to the browser. The API reads it only server-side. The public exchange WebSocket endpoints do not require exchange credentials.

Start the worker on a long-running process host with Python 3.12 and the API extra installed:

```bash
python -m pip install -e ".[api]"
atlas-market-data-worker
```

The worker is not a Vercel serverless function. Run it as a continuously supervised background process with restart-on-failure, private Redis access and outbound access to the two public WebSocket endpoints. Start with one worker process.

### Vercel free-tier pilot

The backend includes a deliberately restricted Vercel Daemon profile in `src/Dockerfile.market-data`, with a separate `src/pyproject.toml` so the image installs only the worker's runtime dependencies. It starts with **BTCUSDT on Binance Spot only**, retains at most 100 events, and flushes every 14 seconds. It does not need exchange API credentials. The pilot requires both ticker and candle inputs to be no more than 15 seconds old before publishing; this matches the API and agent snapshot freshness window and prevents one stalled upstream channel from making stale data appear current. The flush interval is configurable up to 60 seconds, but the source-age ceiling should not exceed consumer freshness.

For one symbol and one venue, each successful flush uses two Redis write commands (one `XADD` and one `HSET`). At a 14-second cadence, that is approximately **370,286 write commands per 30 days**, before health checks, snapshot reads, SSE reads, or other consumers. The Upstash Free allowance is therefore suitable only for a controlled pilot. A continuously open SSE client can consume additional commands and exhaust the allowance; monitor Upstash usage and do not treat this free-tier profile as production capacity. The full seven-symbol/two-exchange profile remains disabled in the daemon image until a plan with sufficient command and bandwidth capacity is approved.

## Browser and agent contracts

The SSE endpoint accepts:
- `exchange=binance|bitget`
- `symbols=BTCUSDT,ETHUSDT` (1–20 symbols)
- `event_types=market_snapshot`

Each frame uses the Redis stream ID as the SSE `id`, the event name `market_snapshot`, and the JSON `MarketEvent` as data. The browser's `EventSource` reconnects with `Last-Event-ID`. Consumers verify receive-time freshness and show a stale/disconnected state rather than presenting old prices as live.

Agents receive one fresh snapshot for a specified exchange/symbol or a bounded number of recent events. They get public market data only; no private account credentials or broker functions are exposed.

## Operational requirements and next phases

- Snapshot freshness is checked by the API and agent client. The worker does not publish when either the ticker or 1-minute candle input is stale.
- Add service metrics for upstream connection state, exchange receive lag, last event per symbol, reconnect count, Redis flush latency, stream trimming and SSE client count before unattended strategy use.
- The UI, agents, strategies and future risk consumers must share the same event IDs and source timestamps. Strategy decisions should record the event IDs they used.
- Add trade/depth event support only after exchange-specific sequencing, gap detection, snapshot reconciliation and rate-limit tests.
- Public-market availability does not authenticate user account ownership, order state, balances or fills. Private-account updates remain a separate authenticated integration.
