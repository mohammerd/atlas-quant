# Project Atlas — atlas-quant

**A Shariah-first quantitative research and paper-investment platform.**

Atlas compares equity, FX and cryptocurrency market data while applying a fail-closed Shariah governance policy before a transaction can be considered.

> Research/demo software only. Atlas does not place orders, connect to brokers, provide investment advice, or issue religious rulings. A software policy check is not proof that an asset or transaction is halal. Unknown, disputed, conditional, expired or unauthenticated reviews are blocked by default.
>
> See [the V1 release checklist](docs/V1_RELEASE_CHECKLIST.md) for the supported operating boundary, reproducible commands, evidence and remaining operational sign-off gate.
>
> Atlas V1 starts with daily US-listed common stocks on Nasdaq and NYSE. See [US equities V1 scope and provider evaluation](docs/US_EQUITIES_V1_SCOPE.md) for the market boundary and provider licensing gates.
> The [US equity dataset readiness gate](docs/US_EQUITY_DATA_READINESS.md) defines the evidence required before a dataset can be admitted to internal research.\n>\n> Before adding remote APIs or multi-user persistence, follow the [pre-backend exit criteria](docs/PRE_BACKEND_EXIT_CRITERIA.md) for provider licensing, corporate-action accounting and real-data validation.

## Phase 1, Research v0.4 and Data v0.5 scope

- Compare equities, spot FX and crypto research data through one canonical daily-bar schema.
- Build point-in-time features and next-period labels with separate label-end timestamps.
- Train an optional LightGBM classifier with chronological validation/test partitions and boundary purging.
- Evaluate it with expanding-window walk-forward validation and consecutive, disjoint out-of-sample periods.
- Import local CSVs and fetch read-only public/market-data endpoints.
- Export validated market bars to versioned Parquet snapshots and profile them with DuckDB.
- Preserve provider provenance and distinguish traded volume from FX volume unavailability.
- Validate timestamps, duplicates, OHLC ranges and non-negative volume.
- Provide a long-only/cash baseline backtester with a one-bar execution delay.
- Add a separate fixed-weight, long-only multi-asset portfolio benchmark with exact shared-timestamp alignment and explicit cash residuals.
- Charge configurable fees and slippage; compare a moving-average trend baseline with buy-and-hold.
- Enable cash-funded crypto spot for the long-only paper strategy runner (`allow_crypto=True`). A per-instrument review is optional by default and can be enforced with `require_crypto_spot_review=True`; futures and other derivatives remain excluded. FX stays disabled.
- No live execution, broker credentials or LLM/foundation-model fine-tuning in this milestone.

## Quick start

Requires Python 3.12+.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev,research,crypto,data]"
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

## Run a multi-asset portfolio baseline

The portfolio command replays a predeclared long-only allocation across multiple instruments. Supply one canonical CSV or Atlas Parquet file per instrument; the identifier before `=` must match the identifier stored in the dataset:

```bash
atlas research portfolio-backtest \
  --input SPY=datasets/spy.parquet \
  --input QQQ=datasets/qqq.csv \
  --weight SPY=0.60 \
  --weight QQQ=0.30 \
  --fee-bps 5 \
  --slippage-bps 5 \
  --periods-per-year 252
```

Without `--weight`, Atlas uses equal weights. Explicit weights must cover every instrument and sum to 1.0 or less; the remainder stays in zero-yield cash. Atlas requires the same quote currency and bar timeframe and uses only exact shared UTC timestamps. Missing prices are not forward-filled. The portfolio is rebalanced at each shared close, with estimated fees and slippage charged on traded weight. The engine does not optimize weights, convert currencies, model corporate actions, or create orders. See [docs/PORTFOLIO_RESEARCH.md](docs/PORTFOLIO_RESEARCH.md) for the execution contract and limitations.

## Supervised forward equity observation

Atlas includes a foreground, read-only daily equity observer. It records a baseline, newly confirmed daily bars and shadow strategy target weights in a hash-chained JSONL record. It does not create paper orders, evaluate Shariah/risk gates or write to the paper ledger. Alpha Vantage daily equity data is unadjusted and its usage rights remain subject to provider terms.

See [docs/FORWARD_PAPER_OBSERVATION.md](docs/FORWARD_PAPER_OBSERVATION.md) for setup, command options and evidence limitations.

## US equity dataset readiness

Before admitting a Nasdaq or NYSE common-stock dataset to internal research, validate its data, manifest and external evidence bundle:

```bash
atlas data check-us-equity-readiness \
  --input datasets/aapl.csv \
  --evidence datasets/aapl-readiness.json
```

The command fails closed on missing or mismatched manifest provenance, instrument reference, data rights, exchange sessions or corporate actions. It requires a real evidence bundle; it does not create approvals or establish Shariah compliance. See [US equity dataset readiness](docs/US_EQUITY_DATA_READINESS.md).

## Cryptocurrency spot data

The Binance and CCXT adapters are generic public spot-data adapters, not a fixed coin list. They can fetch BTC, ETH and other pairs when the selected exchange lists the pair and supports the required native OHLCV timeframe. For example, Binance symbols include `BTCUSDT` and `ETHUSDT`; CCXT unified symbols include `BTC/USDT` and `ETH/USDT` when listed.

These records use the `crypto` asset class and remain separate from US equities. Cash-funded crypto spot is enabled by default in `ShariahPolicy` (`allow_crypto=True`) and can run through the existing long-only paper strategy runner without a separate per-token adviser record. Set `require_crypto_spot_review=True` to require current, approved review evidence for the exact instrument and `spot` scope. Atlas has no curated or screened crypto universe, so this software setting is not a blanket religious ruling for every token or venue. Cash funding, no borrowing or leverage, no interest/swap charge, and ownership/possession before selling remain enforced. Futures, forwards, options, perpetuals, CFDs, spread betting and short selling remain blocked. Data availability is not permission to trade.

## Run the predictive research experiment

Install the optional LightGBM research dependency:

```bash
python -m pip install -e ".[dev,research]"
```

Then run the next-period direction experiment on one instrument's canonical OHLC CSV or Atlas Parquet dataset:

```bash
atlas research train-lightgbm \
  --input datasets/your-instrument.csv \
  --lookback 20 \
  --horizon 1 \
  --train-ratio 0.60 \
  --validation-ratio 0.20
```

The model predicts whether the next bar closes above the decision bar's close. The pipeline computes features through the decision bar only, keeps labels separate, purges boundary-overlapping labels, chooses model iterations on validation data and reports metrics once on the final chronological test partition. It compares with a majority-class baseline. This is not a trading signal, expected return or evidence of profitability. Use real, properly licensed and correctly adjusted data; synthetic fixtures are for software tests only. See docs/RESEARCH_PROTOCOL.md.

## Run expanding-window walk-forward evaluation

Run the classifier over multiple consecutive out-of-sample periods:

~~~bash
atlas research walk-forward-lightgbm --input datasets/your-instrument.csv --lookback 20 --horizon 1 --initial-train-ratio 0.50 --validation-ratio 0.15 --test-ratio 0.10
~~~

Each fold expands the historical training window, chooses the boosting iteration using only that fold's validation data, and evaluates on a new test window. Test windows do not overlap; labels that reach a later test window are purged at the boundary. The report includes pooled out-of-sample metrics, per-fold metrics, fold-to-fold dispersion, and a training-period positive-rate baseline. Use enough historical data to produce at least two folds.

Do not repeatedly tune parameters against the same walk-forward periods and then treat those periods as independent confirmation. Preserve a separate final locked holdout for the final model assessment. This command is a classification research tool, not a strategy backtest, expected-return model, transaction instruction, or evidence of profitability.

## Run a Shariah-gated paper simulation

Use real, licensed historical data with a reviewed corporate-action policy. The command uses the SQLite paper ledger and applies independent risk and Shariah policy checks before a simulated order can be accepted. Equities require exact-instrument review evidence; cash-funded crypto spot is enabled by default without a mandatory per-token review; FX remains disabled and futures/derivatives remain blocked.

For US equities, `paper-simulate` requires `--readiness-evidence` in addition to a verified CSV manifest. This versioned bundle covers exact instrument identity, raw unadjusted USD share bars, exchange sessions, permitted internal data use and complete corporate-action history. The runner applies the supplied split/dividend events before same-date processing, restates earlier strategy bars into current share units, and settles dividend receivables on or after payment dates. A passing report is limited to internal research; it does not authenticate provider or reviewer claims. See [US-equity readiness](docs/US_EQUITY_DATA_READINESS.md) and [paper ledger accounting](docs/PAPER_LEDGER.md).

Without a review file, equity proposals remain blocked by the missing-review rule. Crypto spot does not require a per-token review by default:

```bash
atlas research paper-simulate \
  --input datasets/your-reviewed-instrument.csv \
  --account-id paper-demo-001 \
  --strategy moving-average \
  --fast-window 20 \
  --slow-window 50 \
  --readiness-evidence datasets/your-instrument-readiness.json
```

To provide current exact-instrument review evidence, pass a JSON file keyed by the canonical instrument identifier:

```json
{
  "YOUR-EXACT-INSTRUMENT-ID": {
    "status": "approved",
    "reviewer": "Qualified reviewer name",
    "methodology": "Reviewed screening methodology and version",
    "decision_reference": "Adviser decision reference",
    "reviewed_at": "2026-12-01T00:00:00Z",
    "expires_at": "2027-01-01T00:00:00Z",
    "transaction_scope": "spot"
  }
}
```

The example values are placeholders, not approval evidence. Only genuine, current, qualified-adviser review records should be used. The command requires a new account ID for every replay; it writes the SQLite ledger under `.atlas/paper-ledger.sqlite3` and an immutable experiment result under `.atlas/runs`. Override those locations with `--ledger` and `--run-dir`. FX remains blocked by the default policy. Crypto spot is enabled under the cash-funded spot-only policy and independent risk checks. Exact-instrument review is optional by default and can be required with `require_crypto_spot_review=True`. Paper fills are simulated at the next bar close and include configured fees and slippage; they are not broker fills or a profitability claim.

The local development dashboard exposes saved simulation records at the Paper portfolio workspace. It is read-only and remains disabled outside local development mode.

## Optional read-only data connectors

```bash
atlas data fetch-binance --symbol BTCUSDT --quote USDT --interval 1d --limit 100 --output datasets/raw/btcusdt.csv

# Optional: use CCXT for other supported spot exchanges.
python -m pip install -e ".[crypto]"
atlas data fetch-ccxt --exchange kraken --symbol BTC/USD --timeframe 1d --limit 100 --output datasets/raw/btcusd-kraken.csv

export ALPHAVANTAGE_API_KEY="your-key"
atlas data fetch-av-equity --symbol SPY --currency USD --output datasets/raw/spy.csv
atlas data fetch-av-fx --base EUR --quote USD --output datasets/raw/eurusd.csv
```

Binance uses public spot klines only. CCXT is an optional MIT-licensed dependency for public spot OHLCV across supported exchanges; Atlas requires native OHLCV support and rejects derivative markets and emulated candles. The adapter accepts no credentials and does not call private account or order methods. Exchange-specific market availability, quotas, incomplete latest candles, data rights and commercial-use terms still require review. Alpha Vantage requires an API key. Its equity adapter uses raw/unadjusted daily data, unsuitable for total-return backtests without corporate-action adjustments. FX volume is marked unavailable, not fabricated.

## Optional Parquet storage and DuckDB profiling

Install the optional data tools:

~~~bash
python -m pip install -e ".[data]"
~~~

Convert a validated canonical CSV dataset into a versioned Parquet snapshot:

~~~bash
atlas data export-parquet --input datasets/raw/spy.csv --output datasets/processed/spy.parquet
atlas data validate-parquet --input datasets/processed/spy.parquet
atlas data profile-parquet --input datasets/processed/spy.parquet
~~~

Atlas uses PyArrow to preserve OHLCV values as exact decimal columns and timestamps as UTC. The exporter stores the source CSV SHA-256 and, when present, the verified source-manifest checksum and its current review status in Parquet metadata. DuckDB profiles row counts and date coverage by instrument/venue/timeframe without first materialising the complete dataset in Python. Existing Parquet files are not overwritten unless you pass the --overwrite option.

A verified source manifest does not mean data rights are verified: provider manifests default rights to unverified. Parquet checksums do not authenticate a provider, validate corporate actions or establish Shariah permissibility. The historical research commands `atlas research backtest`, `train-lightgbm` and `walk-forward-lightgbm` accept canonical CSV or Atlas Parquet input. `paper-simulate` accepts Parquet for non-equity spot research such as crypto; the US-equity paper path requires a canonical CSV because its exact checksum, rights approval and corporate-action evidence are bound to the CSV sidecar and readiness bundle. Each research run records the exact input-file SHA-256 and its format. Parquet files are schema/OHLCV validated, and embedded source-manifest details remain unauthenticated metadata claims rather than independently verified provenance. The SQLite paper ledger remains separate from Parquet analytics.

Use the same workflow commands with a Parquet input:

~~~bash
python -m pip install -e ".[dev,research,data]"

atlas research backtest --input datasets/processed/spy.parquet
atlas research train-lightgbm --input datasets/processed/spy.parquet
atlas research walk-forward-lightgbm --input datasets/processed/spy.parquet
~~~

The historical paper simulator also accepts Parquet. Without an exact-instrument review record, the default-deny Shariah gate blocks proposals:

~~~bash
atlas research paper-simulate \
  --input datasets/processed/spy.parquet \
  --account-id paper-parquet-demo
~~~



## Atlas research dashboard

The responsive research interface is under `apps/dashboard`. It uses Next.js App Router, React, TypeScript, Tailwind CSS, shadcn/ui-compatible local components, Lucide icons and TradingView Lightweight Charts.

Run it locally:

```bash
cd apps/dashboard
npm install
npm run dev
```

This is an interface preview only. Its chart is labelled synthetic; no live feed, Python API, authentication, broker account or order execution is connected. The dashboard reports current CLI capabilities and governance boundaries without inventing live metrics. See [docs/DASHBOARD_ARCHITECTURE.md](docs/DASHBOARD_ARCHITECTURE.md).

## Dataset provenance and corporate actions

Provider download commands also create a `.csv.manifest.json` sidecar with a SHA-256 checksum, retrieval metadata, non-secret request parameters, adjustment label and corporate-action coverage. Verify the snapshot before research:

```bash
atlas data verify-manifest --input datasets/your-instrument.csv
```

For an existing local CSV, use `atlas data create-manifest`; omit `--retrieved-at` when the time is unknown rather than inventing one. Manifests default data rights to `unverified` and do not authenticate the provider or grant redistribution rights. Research output warns when a manifest is missing and stops if an existing manifest checksum no longer matches. The Alpha Vantage equity adapter currently fetches raw, unadjusted OHLCV; it does not include split/dividend adjustments. See docs/DATASET_MANIFESTS.md before drawing conclusions from real historical data.

## Structure

- src/atlas_quant/models.py — canonical market data types
- src/atlas_quant/data/ — CSV/Parquet storage, DuckDB profiling, Binance/Alpha Vantage/CCXT adapters, validation, inventory and provenance
- src/atlas_quant/compliance/ — default-deny Shariah policy prototype
- src/atlas_quant/research/ — baseline strategies and leakage-aware backtester
- docs/ — architecture, data contract, research protocol, dependency inventory and draft Shariah charter
- examples/ — illustrative-only sample dataset
- scripts/ — synthetic demo data generator
- tests/ — unit tests
- .github/workflows/ci.yml — CI

Never commit credentials or private datasets. Do not treat model output as a fatwa. The Shariah charter remains an engineering draft pending qualified adviser review.


## Research run records

Completed CLI backtests and model evaluations are saved as local run artefacts. See [Experiment run records](docs/EXPERIMENT_RUNS.md) for the schema, provenance fields and local dashboard boundary.
