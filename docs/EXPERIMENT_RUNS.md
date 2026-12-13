# Local experiment run records

The Atlas CLI saves one JSON artefact for each completed single-instrument backtest, multi-asset portfolio benchmark, LightGBM test run, expanding walk-forward evaluation and gated paper simulation.

## Default location

From the repository root, run a research command as usual:

```bash
atlas research backtest --input datasets/my-data.csv
```

The CLI writes a new run record under:

```text
.atlas/runs/<timestamp>-<random-id>.json
```

The run directory is ignored by Git. No existing run is updated by a later experiment. To use another local directory, pass `--run-dir`:

```bash
atlas research backtest --input datasets/my-data.csv --run-dir reports/local-runs
atlas research train-lightgbm --input datasets/my-data.csv --run-dir reports/local-runs
atlas research walk-forward-lightgbm --input datasets/my-data.csv --run-dir reports/local-runs
atlas research paper-simulate --input datasets/my-data.csv --account-id paper-run-001 --run-dir reports/local-runs\natlas research portfolio-backtest --input AAA=datasets/aaa.csv --input BBB=datasets/bbb.parquet --run-dir reports/local-runs
```

## Record contents

Each `atlas.experiment-run.v1` record contains:
- A unique run ID, UTC creation timestamp, command, method name and completed status.
- Dataset filename and format, SHA-256 of the exact CSV or Parquet bytes, observation count, instrument, asset class, venue, timeframe, currency, source, adjustment label and time coverage.
- For Parquet inputs, the original CSV checksum and embedded source-manifest/provider/data-rights fields are retained separately as metadata claims; they are not promoted to independently verified manifest evidence.
- Dataset manifest status, manifest checksum/provider where available, and recorded data-rights status.
- Research configuration or backtest cost assumptions. Paper-simulation records also include portfolio snapshots, simulated orders and fills, risk/Shariah decisions, and audit-chain verification. They never include broker credentials or live order identifiers.
- Summary metrics for the run and the complete JSON research report returned by the Python research workflow.
- For backtests, deterministic display samples of the strategy and buy-and-hold equity curves, including drawdown at each sampled point; up to 1,500 points per series with both endpoints preserved.
- Code revision only when `ATLAS_CODE_REVISION` or the CI-provided `GITHUB_SHA` environment variable is set.

The artefact does not embed the source CSV observations, local absolute dataset path, provider endpoint, provider request parameters or credentials. A stored dataset checksum allows later comparison with the exact CSV or Parquet snapshot used for the run; it does not authenticate the data provider, establish market-data rights, or prove that the underlying market data is correct.

The CLI does not save trained model binaries. LightGBM run records contain configuration, evaluation metrics, feature-importance summaries and fold diagnostics, not a deployable model or trade signal.

## Multi-asset portfolio records

The fixed-weight multi-asset command writes a separate `atlas.portfolio-experiment-run.v1` schema. A portfolio run records:
- One dataset record per instrument, including that input's file name, format, SHA-256, observation count, individual coverage range, venue, timeframe, quote currency, adjustment label, manifest status and recorded data-rights status.
- Exact UTC shared-timestamp coverage and per-instrument observation counts and exclusions.
- Target weights, residual cash weight, fees, slippage, annualization assumptions, the code revision when available, and summary performance metrics calculated from the full portfolio equity series. The saved display curve is deterministically sampled to at most 1,500 points, with both endpoints preserved and drawdowns calculated from the full-history high-water mark.
- Each input's provenance record separately. Parquet-embedded source-manifest claims remain explicitly unauthenticated metadata; CSV sidecars are verified against their source bytes before loading.
- No raw source observations or local absolute dataset paths.

The dashboard reads both run schemas in development mode. Portfolio records display all input hashes and provenance statuses, target allocations, cash allocation, equity history and risk/performance metrics. Each input's data rights must be assessed independently; there is no single portfolio-level rights approval.

## Local dashboard

When the Next.js dashboard is started in development mode on localhost, the Experiments page reads:
- `GET /api/experiments` for up to the latest 100 run summaries.
- `GET /api/experiments/{run_id}` for one selected full run artefact.

Both endpoints are disabled unless `NODE_ENV=development`. The supported `npm run dev` script binds Next.js to `127.0.0.1`, so remote machines cannot connect to the run API. The request host and any supplied origin are also checked as defense in depth; those headers are not treated as proof of a local network peer. Do not override the development host to `0.0.0.0` or another network interface. Run artefacts are size-limited when read by the dashboard. Set `ATLAS_RUNS_DIR` to override the default `.atlas/runs` location (absolute or relative to the dashboard process working directory).

These routes are a local developer integration, not a production API. They have no user authentication, role-based authorization or shared persistence. Do not deploy them to expose private research. Before a remote dashboard can read run records, add authenticated read-only endpoints, researcher/reviewer authorization, audit logging, data-entitlement controls, retention and backup.

## Interpreting run results

Backtest results are historical simulations with the execution timing and cost assumptions stored in the record. Paper-simulation records replay the strategy through the independent Shariah/risk gates and local SQLite ledger; their fills are simulated at the next bar close and are not exchange or broker transactions. Classification accuracy, log loss and Brier score are model-evaluation metrics, not expected returns. Walk-forward folds are chronological diagnostics and do not replace a separately locked final holdout.

Backtest headline metrics are computed from the full equity curves. The dashboard charts use a deterministic, evenly spaced sample of up to 1,500 points per series to bound local artefact size; drawdown values at those points are calculated against the full-history high-water mark. A run is not an investment recommendation, a live trading signal, a Shariah ruling or evidence of profitability. A manifest checksum match is not proof of market-data validity, licence rights or instrument permissibility.
