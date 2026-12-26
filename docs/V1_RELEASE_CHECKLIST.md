# Atlas V1 release checklist

## Release contract

Atlas V1 is a local-first quantitative research and historical paper-simulation demo. It does not place real orders, hold funds or provide investment advice. It includes read-only Binance Spot and Bitget UTA V3 account-inspection clients, but no real account has been connected by Atlas and neither client can place/cancel orders or move funds.

The current paper strategy runner handles one instrument per simulation. The multi-asset portfolio command is a separate fixed-weight historical research benchmark; it is not multi-asset paper execution.

The dashboard's dataset and run-artifact APIs are local-development-only. Do not expose the local dashboard or its file-backed APIs to a network or public deployment. There is no authenticated multi-user service in V1. The API has authenticated workspace-scoped mandate management routes, but these remain inaccessible until a trusted OIDC/JWT adapter is configured; they do not create or submit orders.

## 1. Clean environment and automated checks

Requirements: Python 3.12+ and Node.js 22.3+.

From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev,research,crypto,data]"
pytest
ruff check src tests
```

Run dashboard checks:

```bash
cd apps/dashboard
npm install --no-audit --no-fund
npm run typecheck
npm run lint
npm run build
```

The dashboard development command binds to loopback (`127.0.0.1`). Do not change it to `0.0.0.0` or expose the development-only APIs remotely.

## 2. Prepare and verify a real dataset

Use data that you are entitled to store and analyse. Record the provider, retrieval time, request parameters, adjustment methodology and corporate-action coverage accurately.

```bash
atlas data validate --input datasets/your-equity.csv
atlas data report --input datasets/your-equity.csv
atlas data verify-manifest --input datasets/your-equity.csv
atlas data inventory --root datasets --output .atlas/dataset-inventory.json
```

For a date-bounded Binance Spot snapshot, run the downloader and then require the technical completeness report to pass:

```bash
python -m scripts.download_binance_spot_history \
  --symbol BTCUSDT --quote USDT --interval 1d \
  --start 2020-01-01T00:00:00Z \
  --end 2026-12-24T00:00:00Z

atlas data check-binance-history --input .atlas/datasets/BTCUSDT-1d.csv
```

The check uses the verified manifest's requested time range and detects missing, extra and unfinished fixed-interval candles. It does not verify data rights or suitability. The dataset and manifest stay in ignored local storage; do not commit or redistribute the raw data.

For a CSV you already have, create a manifest only with truthful provider and retrieval information:

```bash
atlas data create-manifest \
  --input datasets/your-equity.csv \
  --provider YOUR_PROVIDER \
  --endpoint YOUR_DOCUMENTED_ENDPOINT \
  --corporate-action-coverage YOUR_RECORDED_COVERAGE
```

Omit `--retrieved-at` when the actual retrieval time is unknown. A manifest checksum proves only that the current bytes match the sidecar; it does not prove the provider is authentic, that the data is complete, or that you have redistribution rights.

The existing Alpha Vantage equity adapter fetches raw, unadjusted daily OHLCV. Do not use it for return or performance conclusions across splits and distributions without a separately sourced and documented adjustment process. Crypto spot datasets are eligible for cash-funded paper simulation under `allow_crypto=True` without a mandatory per-token adviser review by default. Set `require_crypto_spot_review=True` to require current, complete, approved review evidence for the exact instrument and `spot` scope. Cash funding, no borrowing/leverage, no interest/swap charges, and ownership/possession before selling remain required. Derivative structures remain excluded.

Optional Parquet conversion and validation:

```bash
atlas data export-parquet --input datasets/your-equity.csv --output datasets/processed/your-equity.parquet
atlas data validate-parquet --input datasets/processed/your-equity.parquet
atlas data profile-parquet --input datasets/processed/your-equity.parquet
atlas data inventory --root datasets --output .atlas/dataset-inventory.json
```

Parquet embedded provenance is descriptive metadata, not an independently authenticated source manifest.

## 3. Run research

Single-instrument baseline:

```bash
atlas research backtest --input datasets/your-equity.csv --fee-bps 5 --slippage-bps 5
```

Multi-asset fixed-weight research benchmark:

```bash
atlas research portfolio-backtest \
  --input ASSET_A=datasets/asset-a.parquet \
  --input ASSET_B=datasets/asset-b.parquet \
  --weight ASSET_A=0.60 \
  --weight ASSET_B=0.30 \
  --fee-bps 5 \
  --slippage-bps 5
```

Leakage-aware classifier and walk-forward evaluation (research metrics only, not trade signals):

```bash
atlas research train-lightgbm --input datasets/your-equity.csv
atlas research walk-forward-lightgbm --input datasets/your-equity.csv
```

Keep the final holdout locked. Do not repeatedly tune on the same out-of-sample windows and present them as independent confirmation.

## 4. Exercise paper controls safely

The default-deny path must work without any review file. Run the paper simulation without `--shariah-reviews` and inspect the saved rejected decisions. Missing evidence must not produce a fill.

For a permitted equity instrument, the paper simulation requires genuine, current, exact-instrument review evidence from a qualified adviser. Do not copy the test fixtures or README placeholders. The review JSON must use the canonical instrument ID as its key and contain the required status, reviewer, methodology, decision reference, timezone-aware review/expiry timestamps and transaction scope.

Example command (replace the dataset, account ID and review file with real, appropriate inputs):

```bash
atlas research paper-simulate \
  --input datasets/your-reviewed-equity.csv \
  --account-id paper-v1-unique-run-001 \
  --strategy moving-average \
  --fast-window 20 \
  --slow-window 50 \
  --shariah-reviews path/to/genuine-current-reviews.json
```

Each historical replay requires a fresh account identifier. The default local ledger is `.atlas/paper-ledger.sqlite3`; immutable run records are written under `.atlas/runs`. Inspect the run's gate decisions and `audit_chain_verified` value. All fills are simulated at the next bar close and are not broker fills.

FX transaction authorization remains disabled by default. Cash-funded crypto spot is enabled by default without a mandatory per-token review; `require_crypto_spot_review=True` enables that stricter gate. This is an Atlas software policy, not a universal religious ruling on every token or venue. Futures, forwards, options, perpetuals, CFDs, spread betting and short selling remain excluded. Never invent review evidence. A software pass is not a fatwa or proof of permissibility.

## 5. Capture supervised forward equity observations

The supervised observer uses Alpha Vantage daily equity data and does not create paper orders or fills. Set the key in your shell environment and check your provider account's current quota and entitlement:

```bash
export ALPHAVANTAGE_API_KEY="your-key"

atlas research observe-equity \
  --symbol YOUR_EQUITY_TICKER \
  --currency USD \
  --polls 3 \
  --interval-seconds 86400 \
  --strategy moving-average \
  --fast-window 20 \
  --slow-window 50
```

The first poll is a historical baseline. The latest provider candle remains provisional until a later daily bar appears. Inspect the summary and require `forward_bars_confirmed` to be greater than zero before treating the session as evidence of new forward data. Verify the stored JSONL event chain:

```bash
atlas research verify-observation \
  --input .atlas/observations/SESSION_ID.jsonl
```

A valid chain proves only that the event sequence has not been ordinarily altered. The observer records shadow strategy weights; it does not run Shariah or risk gates, create paper orders, produce fills or write to the SQLite ledger. Alpha Vantage equity bars are unadjusted and rights remain unverified. See [FORWARD_PAPER_OBSERVATION.md](FORWARD_PAPER_OBSERVATION.md).

The command runs in the foreground; it is not a background service. A completed observer session is not, by itself, full paper-trading operational sign-off.

## 6. Inspect the dashboard

Generate the inventory, run at least one research workflow and (where the review evidence is genuine) one paper simulation. Then:

```bash
cd apps/dashboard
npm run dev
```

Open `http://localhost:3000` on the same machine. Review:

- **Datasets:** CSV/Parquet inventory, schema/data validation, checksum and rights status.
- **Experiments:** saved research runs, configurations and diagnostic evidence.
- **Paper portfolio:** cash/positions, simulated fills, pre-trade decisions and per-run audit-chain verification.
- **Compliance:** crypto spot review gate, FX disabled status, derivative exclusions and other policy controls.
- **Audit:** what the local per-run hash chain verifies and what a future workspace-wide event service must provide.

Do not publish local datasets, review evidence, ledger files or experiment records without confirming the relevant data/privacy rights.

## 7. Evidence and remaining sign-off gate

The repository has automated end-to-end tests for reproducible data-to-paper replay, gate outcomes, ledger consistency and audit-chain verification. The Python CI workflow runs pytest and Ruff; Dashboard CI runs TypeScript checking, ESLint and a production Next.js build.

The post-PR-31 main commit (`aa708c0253becba3ce46d68d19388684286f85a6`) passed both workflows. Python CI reports 271 tests passed and Ruff passed; Dashboard CI completed typecheck, ESLint and production build:

- Python CI: https://github.com/mohammerd/atlas-quant/actions/runs/49636987816
- Dashboard CI: https://github.com/mohammerd/atlas-quant/actions/runs/49636987881

**The forward observer is implemented, but no genuine observation session is yet evidenced in the repository.** Run `atlas research observe-equity` against real, entitled equity data and require `forward_bars_confirmed > 0`; verify the JSONL chain with `atlas research verify-observation`. This observer only records shadow strategy weights: it does not evaluate Shariah/risk gates, create paper orders or fills, or write to the paper ledger. The existing `paper-simulate` command remains a historical replay. A separately supervised, gated paper-ledger observation remains a sign-off task if any paper fills are to be permitted, and it requires properly adjusted data plus genuine current instrument-specific qualified-adviser review evidence. Do not describe a CI fixture or historical replay as forward observation.

V1 is not signed off for remote or multi-user deployment. That requires a separate authenticated API, role-based authorization, protected audit storage, backups/recovery and data-entitlement controls. See [PRE_BACKEND_EXIT_CRITERIA.md](PRE_BACKEND_EXIT_CRITERIA.md) for the ordered data/accounting tasks and backend start gate.
