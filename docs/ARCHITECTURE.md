# Project Atlas architecture — V1

## Operating mode

Local-first quantitative research and paper-investment preparation. V1 has no production live-order route, custody, deposits, withdrawals or investment-advice functionality. Read-only, signed account-inspection clients exist for Binance Spot and Bitget UTA V3, but no real account is connected or verified by Atlas, and these clients cannot submit/cancel orders or move funds. The dashboard's file-backed APIs are enabled only for local development.

## Implemented layers

1. **Market data:** canonical local CSV inputs plus read-only Binance public spot, Alpha Vantage daily equity/FX and optional CCXT public spot adapters. Provider terms, data entitlements and corporate-action treatment remain separate review obligations.
2. **Canonical data contract:** typed market bars with timezone-aware UTC timestamps, decimal OHLCV, volume semantics, quote currency, timeframe, source and adjustment labels.
3. **Validation and provenance:** timestamp/order/duplicate/OHLCV validation, CSV SHA-256 sidecar manifests, versioned exact-decimal PyArrow Parquet snapshots and DuckDB coverage profiling. Parquet metadata is descriptive and is not a signed provider attestation.
4. **Research:** single-instrument long-only backtesting, point-in-time features, purged chronological LightGBM evaluation, expanding walk-forward testing and fixed-weight multi-asset portfolio backtesting using exact shared timestamps.
5. **Shariah governance:** exact-instrument review for equities and configurable review requirements, with current-date checks for any supplied evidence. FX remains disabled; cash-funded crypto spot is enabled by default without mandatory per-token review, while futures and other derivatives remain blocked.
6. **Independent risk:** fail-closed market-data freshness/validity checks, cash and exposure limits, order-notional limits, order-frequency/cooldown rules, daily-loss and drawdown circuit breakers, and a manual halt.
7. **Paper simulation and accounting:** the existing single-instrument CLI replay and a new multi-market Python runner fill at each instrument's next available bar close after independent policy and risk gates pass. SQLite stores decimal-safe cash by quote currency, long positions, orders, fills, buy-order cash reservations and per-account hash-chained audit events. A fresh account is required for each historical replay.
8. **Standalone dashboard:** the Next.js/React/TypeScript application is maintained in the separate [atlas-quant-web repository](https://github.com/mohammerd/atlas-quant-web) and deployed as its own Vercel project. It calls the FastAPI backend through the configured `NEXT_PUBLIC_ATLAS_API_URL`; only the backend accesses Neon PostgreSQL. The dashboard's local file-backed inventory and experiment routes remain development-only and loopback-bound.
9. **Forward observation:** an optional foreground CLI session polls the read-only Alpha Vantage daily equity adapter, hashes a baseline and appends provisional/confirmed bars plus shadow strategy target weights to a local hash-chained JSONL record. It does not create orders, fills, Shariah decisions or ledger entries.

## Explicit V1 boundaries

- The multi-asset portfolio command remains a historical research benchmark. The separate multi-market paper API is a deterministic historical replay, not an intraday simulator or live execution engine.
- The multi-market paper API requires explicit caller-supplied valuation rates for every non-base currency. Those rates are reporting and risk inputs only, not executable FX quotes.
- Buy-order cash reservations reduce available quote cash, are consumed atomically with paper fills and are released on cancellation or completion. This is local simulated accounting, not an external bank or exchange hold.
- The multi-market API does not yet integrate verified per-instrument corporate-action snapshots; the existing readiness-gated US-equity CLI remains the supported equity replay path when complete split/dividend coverage is required.
- Neither paper simulator is a continuously running forward-observation service or a broker-fill model.
- The forward observer is a signal-shadow data collector only; it is not connected to the paper ledger or independent governance/risk gates.
- The local SQLite hash chain detects ordinary record modification but is not tamper-proof against an actor who can replace the database or rewrite the chain.
- Dataset inventory and experiment APIs have no authentication or role-based authorization and must not be exposed remotely.
- The dashboard does not fetch live prices or display fabricated portfolio balances.
- A software Shariah-policy pass is not a fatwa, authenticated adviser signature or proof that an asset or transaction is permissible.

## Market posture

Equities require exact-instrument, current, qualified-adviser evidence and appropriate data adjustments/rights. FX remains research-only until its sarf workflow and settlement/possession mechanics are reviewed. Cash-funded crypto spot is enabled for paper trading by default without a per-token review; a stricter gate can be enabled with `require_crypto_spot_review=True`. Venue and asset due diligence still matter, and the default is not a blanket religious ruling for all tokens. Futures and other derivative structures remain excluded. Data availability does not establish permissibility.

## Technology

Python 3.12+ and the standard library own the canonical contracts, CLI, Decimal accounting, policy and risk decisions. PyArrow and DuckDB are optional data dependencies; research and paper-simulation commands accept CSV or Atlas Parquet. SQLite is the local transactional paper ledger. LightGBM is an optional research extra; CCXT is an optional public-spot adapter. Polars is deferred until profiling demonstrates a measured need. LEAN and NautilusTrader remain evaluation candidates, not V1 dependencies. PyTorch is deferred until a well-defined dataset and baseline justify neural models.


## Hosted API foundation

The optional FastAPI application lives in `src/atlas_quant/api` and is started with `uvicorn atlas_quant.api.main:app`. The first slice provides liveness and database-readiness checks only. It does not yet expose user, dataset, experiment or paper-account routes and does not replace the dashboard's localhost-only development APIs.

The API uses SQLAlchemy for database connectivity and requires PostgreSQL in production. Local tests may use SQLite. Authentication, workspaces, authorization, database models/migrations, private object storage and background research jobs are subsequent backend milestones; do not expose private data through the API until those controls are implemented and tested.
