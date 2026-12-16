# Atlas V1 — seven-day build and test plan

**Planning window:** Monday 14 December to Sunday 20 December 2026  
**Repository baseline:** `main` after merged PR #34 (15 December 2026)  
**Release target:** local-first V1 research and paper-trading demo  
**Operating boundary:** no real-money orders, broker credentials, exchange private APIs, custody, withdrawals, leverage or unattended live execution.

## 1. What V1 means

Atlas V1 is a reproducible quantitative research and paper-trading system:

`market data → validation and provenance → strategy signal → independent risk gate → Shariah policy gate → paper fill → portfolio ledger → audit history → dashboard`

The aim is to prove the complete system works safely and consistently, not to claim that a strategy is profitable. A strategy is not promoted because it looks good on one backtest. It must survive chronological out-of-sample evaluation, realistic cost assumptions, baseline comparisons and forward paper observation.

The Python research package remains the source of truth for calculations and policy decisions. The dashboard is an analyst interface, not an execution authority.

## Implementation snapshot — 16 December 2026

The following work is already merged on `main`:

- Canonical market-data adapters, validation, CSV provenance manifests, Parquet storage, DuckDB profiling and CSV/Parquet inputs for research and paper-simulation commands.
- Baseline backtests, leakage-aware LightGBM research, purged walk-forward evaluation and fixed-weight multi-asset portfolio backtesting.
- A deterministic single-instrument paper strategy replay and a multi-market Python paper runner that shares one account across instrument series, quote currencies, strategies, policy gates and portfolio-level risk controls.
- SQLite buy-order cash reservations that are checked against available funds, consumed atomically with fills and released on cancellation/completion; reservation lifecycle events are included in the per-account hash chain.
- Local dashboard dataset inventory, saved experiment and paper-run views, plus governance disclosures.
- A supervised, read-only Alpha Vantage daily equity observer that records baseline snapshots, provisional/confirmed bars, shadow strategy weights and a local hash chain. It creates no paper orders or fills.
- US equities V1 selected as daily USD common stocks primarily listed on Nasdaq and NYSE; no data provider is approved yet.
- Typed stock-split, cash-dividend and unsupported corporate-action events. The US-equity CLI now requires a passing verified readiness bundle and supplies its complete event snapshot to historical paper replay; splits, dividend entitlement and payment settlement are applied in event order.
- Read-only Binance and CCXT spot adapters accept generic listed symbols/pairs (including BTC and ETH when available). Cash-funded crypto spot is enabled by default for the existing long-only paper strategy runner; individual review is optional by default and can be enforced with `require_crypto_spot_review=True`. Futures and other derivatives remain excluded; no curated or screened crypto universe exists.
- Python unit tests/Ruff and dashboard typecheck/lint/production-build workflows. PR #37 post-merge Python CI passed with 330 tests and Ruff lint; PR #36 crypto-spot policy is also merged.

Known V1 boundaries that must remain explicit:

- The portfolio-backtest CLI remains a historical research benchmark. The new multi-market Python paper API supports multiple instruments in one account, while the existing paper CLI still handles one instrument per run.
- Both paper runners replay historical bars, not a continuously running forward-observation service. The multi-market API does not yet accept per-instrument corporate-action snapshots; use the readiness-gated single-instrument CLI for US-equity replay where verified split/dividend coverage is required.
- The new forward observer is a separate signal-shadow recorder. It does not evaluate Shariah/risk gates or integrate with the paper ledger, so it does not constitute a forward paper-ledger run.
- Dataset inventory and experiment APIs are local-development-only, with no authentication or role-based authorization. Do not expose them remotely.
- SQLite audit-chain verification is local integrity evidence, not tamper-proof external audit storage. Buy reservations are recorded, but pending incoming/outgoing settlement buckets and a two-leg FX settlement journal are not implemented. The dashboard has no unified workspace-wide event timeline and does not yet consume multi-market runner outputs.
- Provider and reviewer evidence remains supplied, unauthenticated claims. A passing dataset-readiness report is limited to internal research and does not prove Shariah permissibility, commercial data rights or operational data completeness.
- No genuine forward-paper-observation record is committed in the repository. Automated fixtures prove repeatability and gate behaviour, but fixture approvals and synthetic data are not operational evidence.

The code and automated test suite are substantially implemented. V1 operational sign-off still requires a properly licensed and appropriately adjusted equity dataset, genuine current instrument-specific qualified-adviser review evidence, and a supervised forward-observation record. Do not substitute a test fixture for any of those inputs.

### In scope by 20 December

- Read-only historical and public market-data ingestion using existing CSV, Binance public spot, Alpha Vantage and merged CCXT spot adapters.
- Validation, dataset checksums, provenance manifests and clear adjustment/data-rights warnings.
- Repeatable baseline backtests, existing LightGBM experiments and purged walk-forward evaluation.
- A deterministic long-only, cash-funded paper execution simulator with a persistent ledger.
- Independent pre-trade risk checks and the existing default-deny Shariah review gate.
- Saved paper portfolio, positions, order decisions, risk outcomes and per-run audit-chain verification in the local dashboard; workspace-wide audit events remain out of V1.
- Automated tests, reproducible historical replay and a supervised read-only forward shadow-observation session using explicitly entitled data. Shadow observation does not create paper fills; a gated paper-ledger observation is a separate sign-off requirement.

### Explicitly out of scope for V1

- Real-money trading or live order placement.
- Exchange private API keys, broker credentials, deposits, withdrawals or custody.
- Margin, borrowing, leverage, short selling, options, futures, perpetuals, CFDs, spread betting or other derivatives.
- Autonomous ML execution or reinforcement-learning agents.
- Automatic Shariah rulings or automatic instrument approval.
- A public multi-user deployment or production financial-data redistribution.
- Claims of expected returns, guaranteed profitability or a proven trading edge.

The current policy enables equities subject to exact-instrument, current, approved review evidence and all transaction checks. Cash-funded crypto spot is enabled by default without a mandatory per-token review; `require_crypto_spot_review=True` can enforce one. FX remains disabled. Futures, forwards, options, perpetuals, CFDs, spread betting and short selling remain excluded. Any review supplied must be valid and match the exact instrument/scope. Test-only review fixtures must never appear as real religious approval.

## 2. Seven-day delivery schedule

### Day 1 — Monday, 14 December: freeze contracts and V1 architecture

**Build**
- Freeze the paper-only boundary and the event flow above.
- Define typed domain contracts for order intent, paper order, fill, cash balance, position, portfolio snapshot, risk decision and audit event.
- Define deterministic identifiers, UTC timestamps, currency/quantity precision and run/config version fields.
- Define the strategy interface: strategy proposes an intent; it never submits or executes an order.
- Define the independent gate order: schema/data checks, instrument review, Shariah policy, then risk controls; any unknown state fails closed.

**Deliverables**
- Architecture decision record and typed interfaces.
- Test cases for event ordering, duplicate events and blocked proposals.
- No dashboard or strategy feature may invent a price, fill or compliance status.

**Exit check**
- One paper-trade proposal can be represented end-to-end without calling any broker/exchange private API.

### Day 2 — Tuesday, 15 December: paper ledger and deterministic simulator

**Build**
- Implement cash, holdings, average cost, realised/unrealised P&L, fees, slippage and portfolio equity using decimal-safe arithmetic.
- Implement a small paper-order lifecycle: proposed, accepted, rejected, filled and cancelled.
- Support market-style simulated fills only, with a documented next-bar execution rule. Do not pretend daily OHLC data models queue position, partial fills or executable intraday prices.
- Persist ledger events append-only and make event processing idempotent.
- Add ledger invariants: cash cannot go negative, holdings cannot go negative, sells cannot exceed confirmed owned units, a fill cannot be applied twice, and each balance change must reconcile to a ledger event.

**Deliverables**
- Local paper portfolio ledger and deterministic fill simulator.
- Unit tests for buys, sells, fees, slippage, rounding, rejection and restart/replay.

**Exit check**
- Replaying the same dataset and configuration produces the same fills and ending balances.

### Day 3 — Wednesday, 16 December: independent risk and Shariah gates

**Build**
- Add configurable per-order notional and per-instrument allocation limits.
- Add total gross exposure ceiling of 100% of portfolio equity; no negative cash or short exposure.
- Add maximum daily loss and portfolio drawdown circuit breakers, cooldown/maximum-order-frequency controls and a manual kill switch.
- Reject stale, missing, duplicated, out-of-order or invalid prices; stop safely when market data is unavailable.
- Run every proposal through the existing exact-instrument Shariah review contract. Require approved status, current dates, reviewer, methodology, decision reference and matching transaction scope.
- Preserve every accept/reject decision with rule IDs, policy version, timestamps and explanation.

**Deliverables**
- Risk policy module independent of strategy logic.
- Pre-trade decision report and auditable reject reasons.

**Exit check**
- Tests prove that violating any limit, lacking review evidence or using a disabled asset class prevents paper execution. A strategy cannot override a rejection.

### Day 4 — Thursday, 17 December: strategy runner and research promotion rules

**Build**
- Wrap the existing moving-average baseline and buy-and-hold comparator in the strategy interface.
- Keep LightGBM as a research signal/evaluation component only; do not turn its classification output into an automatic order source in V1.
- Use the existing purged chronological splits and expanding-window walk-forward process.
- Require fee/slippage sensitivity, benchmark comparison, untouched final holdout and fold-level reporting before a strategy can be labelled research-qualified.
- Store code revision, data checksum, strategy parameters, policy version and evaluation window with each run.

**Deliverables**
- Repeatable strategy-runner CLI path and saved paper simulation report.
- Baseline and negative-result reporting with clear warnings.

**Exit check**
- Unit tests demonstrate no look-ahead: a signal made at time t cannot earn a return from before its permitted fill time.

### Day 5 — Friday, 18 December: data, persistence and dashboard integration

**Build**
- Keep CCXT public spot ingestion read-only; preserve provider, exchange, symbol, timeframe and request provenance.
- Use DuckDB as the first local analytical store only where it removes real CSV/query friction; use Polars for measured columnar transformations and PyArrow/Parquet for interoperable dataset snapshots. Do not add them merely to increase the dependency count.
- Keep the paper ledger's transactional persistence separate from analytical files. SQLite from the Python standard library is sufficient for this local V1 ledger.
- Connect the dashboard to local paper portfolio snapshots, order decisions, positions, experiment runs, data warnings and audit events.
- Clearly label local/demo mode, stale data, test fixtures and disabled capabilities.

**Deliverables**
- Local paper portfolio visible in the dashboard.
- Dataset → run → simulated order → ledger event traceability.
- No fake account balance, live price or profitable-performance placeholder.

**Exit check**
- Every displayed number can be traced to an input dataset and a saved run or ledger event.

### Day 6 — Saturday, 19 December: integration, fault testing and forward-paper start

**Build and test**
- Run the full test suite, Python lint, dashboard typecheck, dashboard lint and production build.
- Test feed timeout, rate limiting, empty response, stale candles, gaps, duplicate/out-of-order candles, malformed OHLCV, manifest mismatch, corrupted run artefact, process restart and duplicate event replay.
- Test insufficient cash, oversell, order-size limit, exposure limit, daily-loss stop, drawdown stop, stale-data stop and manual halt.
- Test missing, unknown, conditional, disputed, expired, wrong-instrument and wrong-transaction-scope Shariah reviews.
- Run a full historical replay from data ingestion through dashboard and ledger.
- Start a forward paper-observation session using public data only. Record feed gaps and system availability; do not place any exchange order.

**Deliverables**
- CI run links, test report, fault-test report and a versioned forward-paper run record.

**Exit check**
- No unresolved critical issue, no real-money endpoint, no secrets and no strategy bypass of risk/governance gates.

### Day 7 — Sunday, 20 December: complete observation and V1 sign-off

**Build and test**
- Review the forward paper-observation record and reconcile event counts, portfolio ledger and displayed metrics.
- Re-run the final historical replay from a clean environment.
- Confirm repeatability from the documented setup.
- Fix only release-blocking defects; defer new features.
- Tag the V1 research/paper release only if every acceptance criterion below passes.

**Deliverables**
- V1 demo walkthrough, reproducibility instructions, known-limitations list and test evidence.
- Explicit go/no-go decision for any post-V1 testnet or live-execution research.

## 3. V1 acceptance criteria

V1 is complete only when all of these are true:

1. **Reproducibility:** a clean install, documented data input and fixed configuration reproduce the same simulation output.
2. **Data integrity:** invalid OHLCV, duplicate timestamps, stale data and manifest/checksum mismatches are detected and surfaced.
3. **No leakage:** strategy signals obey the documented next-bar execution contract; chronological splits are purged and final holdout remains untouched.
4. **Accounting:** cash, units, fills, costs and portfolio equity reconcile. Splits preserve total basis/value; dividends accrue as non-spendable receivables and settle once; unsupported actions block; no duplicate fill or negative holdings is possible.
5. **Risk:** every paper order passes independent limits; any breach pauses/rejects execution and records a reason.
6. **Shariah governance:** equities require exact-instrument, current, approved review evidence. Cash-funded crypto spot is enabled by default, with optional per-instrument review enforcement. FX remains disabled; futures and other derivative structures remain blocked pending a separate qualified review and explicit policy change.
7. **Auditability:** each run, proposed order, gate decision, simulated fill and ledger change has a timestamp, stable ID and traceable source.
8. **Dashboard honesty:** no fabricated prices, fills, P&L, data connectivity or compliance approvals; charts and metrics are traceable to stored records.
9. **Reliability:** timeout, malformed data, restart and replay tests fail safely and do not duplicate financial events.
10. **CI:** Python tests and lint plus dashboard typecheck, lint and production build all pass on the final commit.
11. **Paper observation:** one documented forward observation is reviewed using real public/entitled data and genuine review evidence. This operational gate is not yet evidenced in the repository; historical replay tests do not satisfy it.
12. **Safety boundary:** there are no real order routes, broker secrets or unreviewed live-trading capabilities in the V1 release.

If any critical accounting, risk, Shariah, data-integrity or security criterion fails, V1 is not signed off. A one-week date is a target, not a reason to weaken a gate.

## 4. Open-source technology policy

Atlas should reuse mature, permissively licensed components where they provide a clear advantage, while owning its canonical domain model, strategy interface, risk engine, Shariah policy integration, paper ledger and evidence trail.

| Component | Atlas decision | Why |
|---|---|---|
| CCXT — MIT | Adopted; public spot data only | Unified market-data API. Private account/order methods stay unused in V1. |
| LightGBM — MIT | Already adopted | Strong tabular research baseline; not an automatic trading authority. |
| DuckDB — MIT | Adopt selectively in V1 | Local analytical queries across CSV/Parquet without running a database server. |
| Polars — MIT | Optional, use when measured | Efficient typed and lazy columnar transformations. |
| PyArrow — Apache-2.0 | Optional, use for Parquet interoperability | Columnar data format and interchange. |
| QuantConnect LEAN — Apache-2.0 | Best full-engine candidate to benchmark after V1 | Mature event-driven multi-asset research/backtesting engine. First prove data, fee, fill and portfolio parity against Atlas. |
| Hummingbot — Apache-2.0/MIT components | Strong later connector/execution candidate; reference now | Mature exchange connector architecture and multi-venue automation. V1 must not import live execution or derivatives paths. Audit component notices and connector-specific behaviour before reuse. |
| PyPortfolioOpt — MIT | Later research candidate | Portfolio allocation and risk-model experiments; never a substitute for hard pre-trade limits. |
| Microsoft Qlib — MIT | Research reference; defer adoption | Broad AI-oriented quant research pipeline, but much wider dependency surface than the current LightGBM workflow. |
| NautilusTrader — LGPL | Defer | Strong event-driven framework, but its current 2.x docs describe Python 3.13–3.15 wheels and release-candidate status; not a one-week fit for Atlas Python 3.12. |
| Freqtrade — GPL-3.0 | Reference only pending legal review | Useful crypto bot/backtesting/dry-run design patterns, but GPL obligations require review before embedding or distributing combined software. |
| vectorbt — Apache-2.0 with Commons Clause | Do not embed in a commercial Atlas product without a separate licence | The Commons Clause restricts selling products/services whose value substantially derives from the software. |

### Selection rules

- Do not add a dependency solely because it is popular or has many stars.
- Pin versions and retain upstream licence/copyright notices and a third-party notices file.
- Review optional dependencies, transitive dependencies, model weights and data-provider terms separately.
- Run a small compatibility and parity spike before adopting a whole trading engine.
- Keep all exchange connectors behind Atlas-owned interfaces. Only explicitly permitted spot products may ever reach the paper simulator.
- Do not treat backtest frameworks, ML libraries or portfolio optimizers as risk controls.
- No library, model or backtest can establish Shariah permissibility or prove future profitability.

## 5. V1 architecture boundary

```text
Read-only market data
        |
Canonical schema + provenance
        |
Validation + freshness checks
        |
Research strategy proposes intent
        |
Shariah policy gate ---- Risk gate
        |                    |
        +------ both pass ---+
                   |
            Paper simulator
                   |
       Immutable ledger events
                   |
       Portfolio / audit views
                   |
           Local dashboard
```

The strategy proposes; it does not authorize. The governance and risk layers are independent of strategy implementation. The paper simulator is the only execution destination in V1.

## 6. Pre-backend exit gate

Do not start the multi-user backend until the data and accounting contracts are reliable. The next engineering phase is obtaining genuine entitled US-equity data and independent adviser evidence, running supervised forward paper observation and reconciling it to the ledger. Do not start backend or live-execution work before these gates pass.

The required order is:

1. Choose the first exchange and confirm provider coverage and written rights for storage, analysis, derived results and any future external display.
2. Keep the typed raw-bar and corporate-action contracts versioned. The paper ledger now applies stock splits to units/prices/basis and accrues/settles cash dividends exactly once; unsupported rights issues, spin-offs, mergers, symbol changes and delistings remain blocked.
3. The US-equity CLI now passes a validated snapshot into the historical runner. Splits are applied before same-day fills, strategy history is restated into current share units, same-day pending orders are cancelled on splits, and due dividends settle once.
4. The US-equity CLI requires a verified manifest and a passing versioned readiness bundle. The separate strategy-promotion contract also requires an explicit instrument-dataset-readiness result.
5. Run the forward observer on entitled real data and separately reconcile a fresh Shariah/risk-gated paper-ledger run with genuine instrument-specific adviser evidence.
6. Freeze the data, review, portfolio and audit domain contracts; only then design the API and persistent multi-user backend.

See [PRE_BACKEND_EXIT_CRITERIA.md](PRE_BACKEND_EXIT_CRITERIA.md) for the provider comparison, NGX/EODHD/FMP evidence, published prices, data-rights cautions, corporate-action design, acceptance checks and proposed backend stack.

## 7. Next after V1

Only after the paper V1 passes its test evidence should Atlas evaluate:
- LEAN engine parity on a small, fixed historical dataset.
- Hummingbot connector architecture in an isolated environment with no production credentials.
- An authenticated read-only API and protected multi-user research workspace.
- A separate, qualified Shariah review of exact assets and transaction mechanics.
- Exchange testnet work, subject to separate security, legal, operational and religious review.

Live-money execution is a separate product milestone and is not implied by completion of V1.
