# Project Atlas — atlas-quant

**A Shariah-first quantitative research and paper-investment platform.**

Atlas compares equity, FX and cryptocurrency market data while applying a fail-closed Shariah governance policy before a transaction can be considered.

> Research/demo software only. Atlas does not place orders, connect to brokers, provide investment advice, or issue religious rulings. A software policy check is not proof that an asset or transaction is halal. Unknown, disputed, conditional, expired or unauthenticated reviews are blocked by default.

## Phase 1 and Research v0.2 scope

- Compare equities, spot FX and crypto research data through one canonical daily-bar schema.
- Import local CSVs and fetch read-only public/market-data endpoints.
- Preserve provider provenance and distinguish traded volume from FX volume unavailability.
- Validate timestamps, duplicates, OHLC ranges and non-negative volume.
- Provide a long-only/cash baseline backtester with a one-bar execution delay.
- Charge configurable fees and slippage; compare a moving-average trend baseline with buy-and-hold.
- Keep crypto and FX disabled for transaction authorization by default.
- No live execution, broker credentials or model fine-tuning in this milestone.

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

## Run the research baseline

Generate deterministic synthetic data (for CLI demonstration only):

```bash
python scripts/generate_synthetic_dataset.py --rows 260 --seed 7
atlas research backtest --input datasets/synthetic_equity.csv --fast-window 20 --slow-window 50 --fee-bps 5 --slippage-bps 5
```

Synthetic data is not historical data and must not be used to claim a strategy has an edge. For actual research, use licensed historical data from a provider and retain the adjustment policy, source, retrieval timestamp and entitlement notes.

The backtester computes each signal using only the history available at that close and applies it at the next bar close. It defaults to 252 annualization periods for equity/FX and 365 for crypto daily bars; override this when your bar calendar requires it. It supports long/cash positions only. Costs are configurable estimates, not executable quotes. Metrics include total/annualized return, annualized volatility, a zero-hurdle Sharpe-like ratio, maximum drawdown, turnover, average exposure and transaction costs. See docs/RESEARCH_PROTOCOL.md for limitations and required validation.

## Optional read-only data connectors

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
- src/atlas_quant/compliance/ — default-deny Shariah policy prototype
- src/atlas_quant/research/ — baseline strategies and leakage-aware backtester
- docs/ — architecture, data contract, research protocol, dependency inventory and draft Shariah charter
- examples/ — illustrative-only sample dataset
- scripts/ — synthetic demo data generator
- tests/ — unit tests
- .github/workflows/ci.yml — CI

Never commit credentials or private datasets. Do not treat model output as a fatwa. The Shariah charter remains an engineering draft pending qualified adviser review.
