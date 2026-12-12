# Project Atlas architecture — Phase 1

## Operating mode
Local-first research and paper-investment preparation. No order router, broker credentials, live execution, custody or investment-advice functionality.

## Layers
1. Read-only provider adapters for Binance public spot klines and Alpha Vantage daily equity/FX data.
2. Canonical market-data contract with timezone-aware timestamps, OHLC, volume semantics, currency and provenance.
3. Data-quality checks for malformed values, invalid OHLC ranges, duplicates and negative volume.
4. Research and later backtesting with out-of-sample/walk-forward evaluation. No model can create an executable order in Phase 1.
5. Shariah governance requiring current instrument- and transaction-scoped review evidence.
6. Future independent portfolio risk controls.
7. Future paper ledger for cash, holdings, fees and settlement; no broker orders.

## Market posture
Equities are the first candidate for deeper research but require exact issuer screening. FX remains research-only until its sarf workflow is reviewed. Crypto remains research-only by default due to differing scholarly positions and asset/venue-specific matters. Data availability does not establish permissibility.

## Technology
Python 3.12+, standard library, CSV and pytest initially. Parquet/DuckDB are optional next steps. LEAN and NautilusTrader are evaluation candidates, not Phase 1 dependencies. LightGBM/PyTorch are deferred until a leakage-resistant baseline exists.
