# Atlas Quant

**AI-native quantitative research and portfolio intelligence, built for disciplined spot-market trading.**

Atlas is being developed into an autonomous quantitative research and portfolio intelligence system. The current market-data milestone adds a live spot terminal for BTC, ETH and other selected USDT pairs, with exchange-native historical candles and public WebSocket updates from Binance Spot and Bitget Spot. The platform also provides reproducible strategy research, paper simulation and auditable decision foundations.

The product is designed for disciplined research rather than casino-style trading mechanics: no borrowing, margin, leverage, short selling, or derivatives. It separates research from execution and keeps missing or uncertain evidence visible instead of silently treating it as verified.


The Python engine and FastAPI backend live in this repository. The independent Next.js application is maintained in [atlas-quant-web](https://github.com/mohammerd/atlas-quant-web) and connects to this API over the versioned `/api/v1` interface.

## Product principles

- **Cash-funded and long-only:** the paper portfolio does not borrow, use margin, or create short positions.
- **Spot markets only:** futures, forwards, options, perpetuals, CFDs, spread bets, and other derivatives are outside the supported transaction scope.
- **Evidence before conclusions:** stale, missing, mismatched, unauthenticated, or incomplete inputs are reported or blocked by the relevant gate.
- **Reproducible research:** runs preserve dataset identity, checksums, configuration, evaluation windows, and code revision when available.
- **No production live-order route:** Atlas persists immutable, human-approved trading mandates with owner/admin approval, revocation and hash-chained audit events. A trusted host-side bridge evaluates the stored mandate against an exact request and fresh host-derived evidence, but it returns an authorization decision only and cannot submit an order. There is still no production venue order adapter, live-account ledger, production credential manager or authenticated trade API for orders. The source now includes Neon Managed Better Auth JWT verification and allowlisted Atlas identity provisioning, but production deployment still requires branch-specific Auth/database configuration. The agent runtime cannot submit live orders.
- **Read-only account verification:** Binance Spot, Bitget UTA V3 and Quidax account readers use GET requests only. Binance and Bitget expose key-permission metadata; the documented Quidax API does not, so its bearer token's underlying write permissions must be verified separately. None of these readers can submit/cancel orders or move funds, and Atlas has not connected a real account. Quidax wallet balances remain raw (balance/locked/staked) and are not converted into spendable funds; its live order route is blocked pending documented client-order idempotency and reconciliation.

## Current market coverage

| Market | Current capability | Important boundary |
| --- | --- | --- |
| US equities | Historical research and gated paper replay for supported common stocks | The CLI paper path requires a verified CSV manifest, instrument-specific review evidence, and a complete readiness bundle for internal research. |
| Crypto spot | Public spot OHLCV data and a cash-funded, long-only paper path | Spot is enabled by default. There is no curated token universe or blanket approval of every asset or venue. |
| FX | Reference-rate data for research | FX transaction simulation remains disabled (allow_fx=False). The current ledger has no multi-currency settlement workflow. |
| Derivatives | Not supported | No margin, leverage, short selling, futures, forwards, options, perpetuals, CFDs, or spread betting. |

Data availability does not establish trading suitability, ownership, settlement, or permission to redistribute provider data.


## License and community

Atlas Quant's original project code and documentation are licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Third-party dependencies remain under their respective licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and the [dependency inventory](docs/OPEN_SOURCE_INVENTORY.md).

Atlas software licensing does not grant rights to market data, provider APIs, exchange content, model weights, or other third-party materials. Check the exact provider and dataset terms before downloading, using, publishing, or redistributing data. The sample bars in examples/sample_bars.csv are illustrative test fixtures, not market history.

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md), follow the [Code of Conduct](CODE_OF_CONDUCT.md), and report security issues using [SECURITY.md](SECURITY.md).

## Review guide

External reviewers can start with the [review guide](docs/REVIEW_GUIDE.md) for the architecture map, trust boundaries, current implementation limits, and commands to reproduce the repository checks.

## Quick start

Requires Python 3.12 or newer.

~~~bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev,research,crypto,data]"
pytest
atlas demo
atlas data validate --input examples/sample_bars.csv
atlas data report --input examples/sample_bars.csv
~~~

`examples/sample_bars.csv` contains clearly identified illustrative DEMO instruments and is only a validation fixture. It is not market history and must not be used for strategy performance claims or investment decisions.

Generate deterministic synthetic data for a CLI demonstration:

~~~bash
python scripts/generate_synthetic_dataset.py --rows 260 --seed 7
atlas research backtest \
  --input datasets/synthetic_equity.csv \
  --fast-window 20 \
  --slow-window 50 \
  --fee-bps 5 \
  --slippage-bps 5
~~~

Synthetic data is for demonstrations and software tests. It is not historical market data and cannot be used as evidence that a strategy has an edge.

The baseline backtester calculates a signal using information available at the decision close and applies it at the next bar close. It supports long/cash positions, configurable estimated costs, and reports return, volatility, drawdown, turnover, exposure, and transaction costs. These figures are historical simulation outputs, not executable quotes or forecasts.

Unless overridden, the research and paper-simulation engines use **$10,000 initial cash, 5 basis points of fees and 5 basis points of slippage** as illustrative defaults. These are not sourced from a broker or exchange, are not calibrated to a particular instrument, and are not live quotes. Override them with documented venue/instrument assumptions before interpreting performance; the selected values are retained in run configuration.

## Research workflows

### Multi-asset portfolio baseline

Replay a fixed, long-only allocation across instruments with the same quote currency and timeframe:

~~~bash
atlas research portfolio-backtest \
  --input SPY=datasets/spy.parquet \
  --input QQQ=datasets/qqq.csv \
  --weight SPY=0.60 \
  --weight QQQ=0.30 \
  --fee-bps 5 \
  --slippage-bps 5 \
  --periods-per-year 252
~~~

Weights must cover every instrument and sum to 1.0 or less; any remainder stays in cash. The command uses exact shared UTC timestamps and does not forward-fill missing prices. It does not optimise weights, convert currencies, or create orders. A separate multi-market paper API is documented in [multi-market paper portfolio](docs/MULTI_MARKET_PAPER_PORTFOLIO.md). See [portfolio research](docs/PORTFOLIO_RESEARCH.md).

### Predictive research

Install the optional LightGBM dependency:

~~~bash
python -m pip install -e ".[dev,research]"
~~~

Run a chronological next-period direction experiment:

~~~bash
atlas research train-lightgbm \
  --input datasets/your-instrument.csv \
  --lookback 20 \
  --horizon 1 \
  --train-ratio 0.60 \
  --validation-ratio 0.20
~~~

Run expanding-window evaluation:

~~~bash
atlas research walk-forward-lightgbm \
  --input datasets/your-instrument.csv \
  --lookback 20 \
  --horizon 1 \
  --initial-train-ratio 0.50 \
  --validation-ratio 0.15 \
  --test-ratio 0.10
~~~

The pipeline uses chronological partitions, purges overlapping label boundaries, selects model iterations on validation data, and reports held-out metrics against a baseline. It is a research experiment, not a trading signal or expected-return model. Preserve a separate final holdout and avoid repeatedly tuning against the same test windows.

## Data quality and US-equity readiness

Atlas validates timestamps, duplicate observations, OHLC ranges, volume semantics, dataset checksums, and supported corporate-action coverage. Provider manifests record source and retrieval metadata but do not grant commercial use or redistribution rights.

For a US-listed common-stock dataset, run the readiness check before internal paper replay:

~~~bash
atlas data check-us-equity-readiness \
  --input datasets/aapl.csv \
  --evidence datasets/aapl-readiness.json
~~~

The paper simulator requires a canonical CSV, its verified manifest sidecar, and a versioned readiness evidence bundle covering the exact instrument, raw unadjusted USD share bars, exchange sessions, permitted internal data use, and complete corporate-action history. The runner applies supplied stock splits and cash dividends in event order and restates earlier strategy bars into current share units.

A passing readiness report is scoped to internal research. Provider and reviewer statements remain unauthenticated claims unless independently verified outside the software. See [US-equity data readiness](docs/US_EQUITY_DATA_READINESS.md), [dataset manifests](docs/DATASET_MANIFESTS.md), and [paper ledger accounting](docs/PAPER_LEDGER.md).

## Cash-funded spot paper simulation

Cash-funded crypto spot is available by default for the long-only paper runner. The Binance and optional CCXT adapters can fetch BTC, ETH, and other pairs when the selected venue lists them and provides native OHLCV support. Exact market availability and venue terms still require independent assessment; Atlas has no curated token-screening list.

Example public spot data retrieval:

~~~bash
atlas data fetch-binance \
  --symbol BTCUSDT \
  --quote USDT \
  --interval 1d \
  --limit 100 \
  --output datasets/raw/btcusdt.csv
~~~

The generic spot adapters use public market data only. They do not accept exchange credentials or call private account, order, margin, futures, or withdrawal methods.

For a date-bounded Binance history snapshot, use the paginated downloader in `scripts/download_binance_spot_history.py`, then check interval completeness with `atlas data check-binance-history --input PATH_TO_CSV`. The command verifies the manifest and detects missing, extra or unfinished fixed-interval candles. It does not verify market-data rights.

To run a historical paper simulation, use real, appropriately licensed data and the evidence required for that instrument:

~~~bash
atlas research paper-simulate \
  --input datasets/your-reviewed-instrument.csv \
  --account-id paper-demo-001 \
  --strategy moving-average \
  --fast-window 20 \
  --slow-window 50 \
  --readiness-evidence datasets/your-instrument-readiness.json
~~~

For equity replay, the readiness evidence file is required. Crypto spot does not require a per-token review by default; set require_crypto_spot_review=True to require a current, exact-instrument review. Paper fills occur at the configured next-bar simulation point and include estimated fees and slippage. The existing CLI runner handles one instrument per run. The Python API `run_multi_market_paper` supports multiple instrument series in one shared account; it is a separate deterministic historical replay, not a live or intraday execution engine.

## FX is not enabled for transactions

The current FX connector supplies reference rates only. It does not show that one currency was debited, another currency was credited, or that the acquired balance became final and available to use. Atlas therefore keeps FX transaction simulation disabled with allow_fx=False.

The paper ledger stores separate cash balances by quote currency, and a new multi-market paper API can replay multiple instruments and strategies in one account. Non-base currency values require explicit caller-supplied valuation rates. This is portfolio valuation, not currency exchange: Atlas does not implement a two-leg FX settlement journal, pending transfer balances, or authenticated settlement posting. The immutable FX proposal and settlement-evidence contracts in `atlas_quant.paper.settlement` validate structure only; they do not authenticate evidence or post balances. FX remains disabled. See [multi-market paper portfolio](docs/MULTI_MARKET_PAPER_PORTFOLIO.md) and [FX settlement design](docs/MULTI_CURRENCY_SETTLEMENT_DESIGN.md).

## Optional data connectors and Parquet

Install optional dependencies as needed:

~~~bash
python -m pip install -e ".[crypto,data]"
~~~

CCXT example:

~~~bash
atlas data fetch-ccxt \
  --exchange kraken \
  --symbol BTC/USD \
  --timeframe 1d \
  --limit 100 \
  --output datasets/raw/btcusd-kraken.csv
~~~

Alpha Vantage requires an API key:

~~~bash
export ALPHAVANTAGE_API_KEY="your-key"
atlas data fetch-av-equity --symbol SPY --currency USD --output datasets/raw/spy.csv
atlas data fetch-av-fx --base EUR --quote USD --output datasets/raw/eurusd.csv
~~~

The equity adapter returns raw, unadjusted daily data. Verify provider quotas, entitlements, regional access, data terms, and corporate-action coverage before using a feed for a research conclusion.

Convert a validated CSV snapshot into Parquet and profile it locally:

~~~bash
atlas data export-parquet --input datasets/raw/spy.csv --output datasets/processed/spy.parquet
atlas data validate-parquet --input datasets/processed/spy.parquet
atlas data profile-parquet --input datasets/processed/spy.parquet
~~~

PyArrow preserves OHLCV values as exact decimal columns and timestamps as UTC. DuckDB profiles row counts and date coverage by instrument, venue, and timeframe. Existing files are not overwritten unless --overwrite is passed.

The historical research commands backtest, train-lightgbm, and walk-forward-lightgbm accept canonical CSV or Atlas Parquet. The US-equity paper path currently requires CSV because its checksum, rights review, and corporate-action evidence are bound to the CSV sidecar and readiness bundle.


## API and agent-job foundation

Install the API dependencies and run the local health-check service:

```bash
python -m pip install -e ".[api]"
uvicorn atlas_quant.api.main:app --host 127.0.0.1 --port 8000
```

The repository includes PostgreSQL-compatible identity/workspace/session/job schemas, Alembic migrations, workspace-scoped agent-session and durable-job route implementations, and a separate worker entrypoint. The API now verifies Neon Managed Better Auth EdDSA JWTs against the branch JWKS, checks verified and explicitly allowlisted accounts, and provisions internal Atlas identities through `GET /api/v1/me`. Private session/job routes remain fail-closed when Auth or the database is not configured. The job worker is a separate process and requires an operator-provided `ATLAS_AGENT_RUNTIME_FACTORY`; the API does not start it automatically.

This is not yet a hosted multi-user product. The Auth verifier is implemented in source but has not yet been configured in a production deployment; no deployment/runtime factory is configured in this repository, no worker is shown as deployed, and dataset/experiment/paper APIs are not available as authenticated hosted workflows. The dashboard's dataset and experiment file APIs remain localhost-only and must not be exposed remotely. See [API backend requirements](docs/API_BACKEND.md).

## Roadmap

The current delivery plan and January 2027 private-beta scope are maintained in [docs/ROADMAP.md](docs/ROADMAP.md). Backend sequencing and remaining real-data evidence gates are documented in [docs/PRE_BACKEND_EXIT_CRITERIA.md](docs/PRE_BACKEND_EXIT_CRITERIA.md).

## Agent foundation

Atlas is introducing a provider-independent agent runtime with specialised Scout, Quant, Research, Trader, Portfolio and Audit roles. Agents receive only explicitly registered tools and role-specific capabilities.

The Trader role is designed to request historical paper simulations through the existing paper engine. The existing deterministic risk and instrument-eligibility policy gates remain authoritative. No agent can access live order routing, exchange-private APIs, wallets, signing keys, deposits or withdrawals.

There is no blockchain dependency or wallet integration in the current product. Research datasets, experiment records and audit evidence remain off-chain. See [Agent architecture](docs/AGENTS.md).

### Run a local agent

The agent runtime supports an operator-configured OpenAI-compatible endpoint and native Tinker Sampling. Select the provider explicitly; credentials must remain in server-side environment secrets and must never be committed.

OpenAI-compatible example:

~~~bash
export ATLAS_AGENT_PROVIDER="openai_compatible"
export ATLAS_AGENT_BASE_URL="https://your-provider.example/v1"
export ATLAS_AGENT_MODEL="your-model-name"
export ATLAS_AGENT_API_KEY="your-secret"
~~~

Tinker / Kimi K3.1-Pro example (install `.[tinker]` first):

~~~bash
export ATLAS_AGENT_PROVIDER="tinker"
export ATLAS_AGENT_MODEL="moonshotai/Kimi-K3.1-Pro:peft:262144"
export TINKER_API_KEY="your-secret"
export ATLAS_AGENT_MAX_REQUEST_COST_USD="0.25"
~~~

Then run the local agent:

~~~bash
atlas agent run \
  --role scout \
  --task "Inspect the available BTC spot dataset and summarise its latest validated bar." \
  --datasets-dir datasets
~~~

The Tinker provider uses the native Sampling SDK and Kimi renderer, not the Tinker Serving OpenAI-compatible endpoint. It estimates the maximum input/output cost before sampling and rejects requests above the configured per-request ceiling. The CLI registers direct CSV/Parquet files in the selected host-managed directory by filename stem. Agent tool calls receive dataset IDs, never filesystem paths. Keep credentials in environment secrets, never in source control.

The Trader role currently supports historical crypto spot paper simulations only. It uses host-defined cash, fee, slippage and risk settings, and requires trusted, operator-managed exact-instrument eligibility review evidence by default. Supply that evidence through the operator-managed --shariah-reviews file; the agent cannot create or modify approvals. Equities remain on their existing readiness-gated paper workflow until the dedicated agent adapter supports those evidence requirements.

Agent portfolio and audit reads are scoped to the AgentToolServices instance that created the simulation. Create one instance per user/workspace. These local tools are not yet exposed through the hosted API or dashboard.

## Atlas research dashboard

The responsive Next.js dashboard is maintained in the separate [atlas-quant-web repository](https://github.com/mohammerd/atlas-quant-web). Its Markets workspace reads public spot ticker and candle data from the FastAPI `/api/v1/markets` routes and connects to the selected exchange's public candlestick WebSocket for live updates.

Requires Node.js 22.3 or newer:

~~~bash
cd apps/dashboard
npm install
npm run dev
~~~

The Markets workspace uses live public exchange data and does not require an API key. This is separate from a private exchange-account connection: no real Binance or Bitget production account is connected to the hosted dashboard. The backend now contains a human-confirmed Binance Spot Testnet-only order path for an explicitly opened BTC/USDT session, with signed balance reconciliation and server-side risk checks; it is not a production live-trading route, Bitget order API, or autonomous-agent trading permission. Production order submission, a complete live portfolio ledger and automated execution remain disabled. Dataset and experiment file APIs remain development-only and must not be exposed remotely.

## Project structure

- src/atlas_quant/models.py — canonical market-data types.
- src/atlas_quant/data/ — CSV/Parquet handling, validation, manifests, corporate actions, and public data adapters.
- src/atlas_quant/compliance/policy.py — configured instrument and transaction eligibility rules.
- src/atlas_quant/research/ — baseline strategies, portfolio research, and model evaluation.
- src/atlas_quant/paper/ — paper contracts, local ledger, order-level cash reservations, pre-trade checks, and single-/multi-market historical paper runners.
- src/atlas_quant/execution/ — human-approved execution contracts, deterministic mandate checks, broker adapter interface, and read-only Binance/Bitget account clients; not production-enabled.
- src/atlas_quant/agents/ — specialised agent profiles, permissions, tool registry, and provider-neutral orchestration runtime.
- apps/dashboard/ — responsive research interface.
- docs/ — architecture, agent boundaries, research protocol, data contracts, paper-ledger rules, and release gates.
- tests/ — unit and integration tests.

## Current limitations

Atlas now includes a live public spot market-data terminal, but it is not yet a production autonomous trading service. Private exchange credential onboarding, live account and portfolio synchronization, venue-specific order submission, a separate live ledger, supervised trading, secure worker operations, backup and recovery, and audited agent-to-execution integration remain unfinished. Commercial use and redistribution of provider data also require independently verified rights.

Never commit credentials or private datasets. Never treat historical performance, model output, or a software policy pass as proof of future results.
