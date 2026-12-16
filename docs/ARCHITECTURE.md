# Project Atlas architecture — V1

## Operating mode

Local-first quantitative research and paper-investment preparation. V1 has no broker credentials, exchange-private API access, live order router, custody, deposits, withdrawals or investment-advice functionality. The dashboard's file-backed APIs are enabled only for local development.

## Implemented layers

1. **Market data:** canonical local CSV inputs plus read-only Binance public spot, Alpha Vantage daily equity/FX and optional CCXT public spot adapters. Provider terms, data entitlements and corporate-action treatment remain separate review obligations.
2. **Canonical data contract:** typed market bars with timezone-aware UTC timestamps, decimal OHLCV, volume semantics, quote currency, timeframe, source and adjustment labels.
3. **Validation and provenance:** timestamp/order/duplicate/OHLCV validation, CSV SHA-256 sidecar manifests, versioned exact-decimal PyArrow Parquet snapshots and DuckDB coverage profiling. Parquet metadata is descriptive and is not a signed provider attestation.
4. **Research:** single-instrument long-only backtesting, point-in-time features, purged chronological LightGBM evaluation, expanding walk-forward testing and fixed-weight multi-asset portfolio backtesting using exact shared timestamps.
5. **Shariah governance:** exact-instrument review for equities and configurable review requirements, with current-date checks for any supplied evidence. FX remains disabled; cash-funded crypto spot is enabled by default without mandatory per-token review, while futures and other derivatives remain blocked.
6. **Independent risk:** fail-closed market-data freshness/validity checks, cash and exposure limits, order-notional limits, order-frequency/cooldown rules, daily-loss and drawdown circuit breakers, and a manual halt.
7. **Paper simulation and accounting:** a deterministic single-instrument CLI replay and a multi-market Python runner fill at each instrument's next available bar close after the independent policy and risk gates pass. SQLite stores decimal-safe multi-currency cash, long positions, orders, fills, order-level buy-cash reservations and per-account hash-chained audit events. A fresh account is required for each historical replay.
8. **Local dashboard:** Next.js/React/TypeScript pages display metadata-only dataset inventory, saved research and paper-run artefacts, paper outcomes and governance boundaries. Local API routes are development-only and loopback-bound.
9. **Forward observation:** an optional foreground CLI session polls the read-only Alpha Vantage daily equity adapter, hashes a baseline and appends provisional/confirmed bars plus shadow strategy target weights to a local hash-chained JSONL record. It does not create orders, fills, Shariah decisions or ledger entries.

## Explicit V1 boundaries

- The multi-asset portfolio command remains a historical research benchmark. The separate multi-market paper Python API is a deterministic historical replay, not an intraday market simulator or live execution engine.
- The single-instrument paper CLI remains the readiness-gated US-equity path. The multi-market Python API has no corporate-action snapshot integration; it must not replace the readiness-gated single-instrument equity path where full split/dividend coverage is required.
- Multi-market base-currency valuation requires explicit caller-supplied rates. Those values are reporting inputs only, not executable FX quotes or evidence of an exchange.
- Buy-order cash is reserved before acceptance and consumed/released by the local ledger. Pending incoming/outgoing settlement balances and authenticated currency-settlement posting are not implemented.
- Neither paper runner is a continuously running forward-observation service or a broker-fill model.
- The forward observer is a signal-shadow data collector only; it is not connected to the paper ledger or independent governance/risk gates.
- The local SQLite hash chain detects ordinary record modification but is not tamper-proof against an actor who can replace the database or rewrite the chain.
- Dataset inventory and experiment APIs have no authentication or role-based authorization and must not be exposed remotely.
- The dashboard does not fetch live prices or display fabricated portfolio balances.
- A software Shariah-policy pass is not a fatwa, authenticated adviser signature or proof that an asset or transaction is permissible.

## Market posture

Equities require exact-instrument, current, qualified-adviser evidence and appropriate data adjustments/rights. FX remains research-only until its sarf workflow and settlement/possession mechanics are reviewed. Cash-funded crypto spot is enabled for paper trading by default without a per-token review; a stricter gate can be enabled with `require_crypto_spot_review=True`. Venue and asset due diligence still matter, and the default is not a blanket religious ruling for all tokens. Futures and other derivative structures remain excluded. Data availability does not establish permissibility.

## Technology

Python 3.12+ and the standard library own the canonical contracts, CLI, Decimal accounting, policy and risk decisions. PyArrow and DuckDB are optional data dependencies; research and paper-simulation commands accept CSV or Atlas Parquet. SQLite is the local transactional paper ledger. LightGBM is an optional research extra; CCXT is an optional public-spot adapter. Polars is deferred until profiling demonstrates a measured need. LEAN and NautilusTrader remain evaluation candidates, not V1 dependencies. PyTorch is deferred until a well-defined dataset and baseline justify neural models.
