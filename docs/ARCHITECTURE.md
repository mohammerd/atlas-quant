# Project Atlas architecture — Phase 1

## Operating mode
Local-first research and paper-investment preparation. No order router, broker credentials, live execution, custody or investment-advice functionality.

## Layers
1. Read-only provider adapters for Binance public spot klines and Alpha Vantage daily equity/FX data.
2. Canonical market-data contract with timezone-aware timestamps, OHLC, volume semantics, currency and provenance.
3. Optional PyArrow Parquet snapshots and DuckDB analytics for local dataset profiling; CSV remains the current research-command input.
3. Data-quality checks for malformed values, invalid OHLC ranges, duplicates and negative volume.
4. Research and backtesting with single-instrument, multi-asset fixed-weight, out-of-sample and walk-forward evaluation. The portfolio benchmark uses exact shared timestamps and does not create an executable order in Phase 1.
5. Shariah governance requiring current instrument- and transaction-scoped review evidence.
6. Portfolio analytics for fixed-weight historical allocation research; independent portfolio risk controls remain future work.
7. Future paper ledger for cash, holdings, fees and settlement; no broker orders.

## Market posture
Equities are the first candidate for deeper research but require exact issuer screening. FX remains research-only until its sarf workflow is reviewed. Crypto remains research-only by default due to differing scholarly positions and asset/venue-specific matters. Data availability does not establish permissibility.

## Technology
Python 3.12+, standard library, CSV, PyArrow and DuckDB. Parquet/DuckDB are optional dependencies used for versioned analytical snapshots and metadata/coverage profiling; research and gated paper commands accept CSV or Atlas Parquet inputs, while the transactional paper ledger remains SQLite. Polars is deferred until profiling demonstrates a measured need. LEAN and NautilusTrader are evaluation candidates, not Phase 1 dependencies. LightGBM is optional for leakage-aware research; PyTorch is deferred until a well-defined dataset and baseline justify neural models.
