# Project Atlas — atlas-quant

**A Shariah-first quantitative research and paper-investment platform.**

Atlas compares equity, FX and cryptocurrency market data while applying a fail-closed Shariah governance policy before any transaction can be considered.

> Research/demo software only. Atlas does not place orders, connect to brokers, provide investment advice, or issue religious rulings. A software check is not proof that an asset or transaction is halal. Unknown, disputed, conditional, expired or unauthenticated reviews are blocked by default.

## Phase 1 scope
- Compare equities, spot FX and crypto research data through one canonical daily-bar schema.
- Import local CSV files and fetch read-only public/market-data endpoints.
- Preserve provider provenance and distinguish traded volume from FX volume unavailability.
- Validate timestamps, duplicates, OHLC ranges and non-negative volume.
- Enforce a documented Shariah policy gate; no live execution.
- Keep crypto and FX disabled for transaction authorization by default.

## Quick start
Requires Python 3.12+.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
pytest
atlas demo
atlas data validate --input examples/sample_bars.csv
atlas data report --input examples/sample_bars.csv
```

Optional read-only connectors:
```bash
atlas data fetch-binance --symbol BTCUSDT --quote USDT --interval 1d --limit 100 --output datasets/raw/btcusdt.csv
export ALPHAVANTAGE_API_KEY="your-key"
atlas data fetch-av-equity --symbol SPY --currency USD --output datasets/raw/spy.csv
atlas data fetch-av-fx --base EUR --quote USD --output datasets/raw/eurusd.csv
```

Binance uses public spot klines only. Alpha Vantage requires an API key. Check current quotas, availability, licensing and commercial-use terms. The Alpha Vantage equity adapter uses raw/unadjusted daily data, unsuitable for total-return backtests without corporate-action adjustments. FX volume is marked unavailable, not fabricated.

## Structure
- src/atlas_quant/models.py — canonical market data types
- src/atlas_quant/data/ — CSV, Binance and Alpha Vantage adapters, validation and reporting
- src/atlas_quant/compliance/ — default-deny Shariah policy checks
- docs/ — architecture, data contract, roadmap and draft Shariah charter
- examples/ — illustrative-only dataset
- tests/ — unit tests
- .github/workflows/ci.yml — CI

Never commit credentials or private datasets. Do not treat model output as a fatwa. The Shariah charter is an engineering draft pending qualified adviser review.
