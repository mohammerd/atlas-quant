# External review guide

This guide maps the current Atlas Quant implementation and identifies the boundaries reviewers should verify. It describes repository code, not a production deployment or a claim that the planned capabilities are complete.

## Start here

1. [README](../README.md) — product scope, setup and current capabilities.
2. [Architecture](ARCHITECTURE.md) — major components and their dependencies.
3. [Data contract](DATA_CONTRACT.md) and [dataset manifests](DATASET_MANIFESTS.md) — canonical bars, validation and provenance.
4. [Paper ledger](PAPER_LEDGER.md), [risk and policy gates](PAPER_RISK_AND_SHARIAH_GATES.md), and [research protocol](RESEARCH_PROTOCOL.md) — simulation, controls and evaluation assumptions.
5. [Agent architecture](AGENTS.md) and [API backend](API_BACKEND.md) — tool permissions, identity boundaries, sessions, jobs and worker behavior.
6. [Automated V1 roadmap](AUTOMATED_V1_ROADMAP.md) — the target design and the explicit release gates for any real-money automation.

## Code map

| Area | Main location | Review focus |
| --- | --- | --- |
| Canonical market data and validation | `src/atlas_quant/models.py`, `src/atlas_quant/data/` | Timezones, decimal precision, duplicate handling, provenance, Binance fixed-interval gap checks, rights metadata and corporate actions. |
| Research and backtesting | `src/atlas_quant/research/` | Look-ahead prevention, chronological splits, fees/slippage, benchmark comparisons and reproducibility. |
| Paper simulation and accounting | `src/atlas_quant/paper/` | Cash reservations, fill ordering, settlement, ledger invariants and audit-chain behavior. |
| Risk and instrument policy | `src/atlas_quant/compliance/`, `src/atlas_quant/paper/pretrade.py`, `src/atlas_quant/paper/risk.py` | Fail-closed handling, current evidence, limits and separation from model output. |
| Agent runtime | `src/atlas_quant/agents/` | Role permissions, tool allowlists, bounded tool loops and host-owned services. |
| Human-approved execution foundation | `src/atlas_quant/execution/` | Immutable proposal fingerprints, approval expiry, kill switch, idempotency and unknown-order reconciliation. |
| Human-approved mandate persistence | `src/atlas_quant/api/trading_mandate_store.py`, `src/atlas_quant/api/trading_mandates.py` | Owner/admin approval, immutable mandate fingerprint, permanent revocation and hash-chained approval history. |
| Exchange account readers | `src/atlas_quant/execution/binance_readonly.py`, `src/atlas_quant/execution/bitget_readonly.py`, `src/atlas_quant/execution/quidax_readonly.py` | GET-only account reads, permission checks where the provider exposes them, response validation and secret-safe errors. Quidax bearer-key scopes are not introspectable through the documented endpoints. |
| Quidax wallet qualification | `src/atlas_quant/execution/quidax_account.py` | Preserve raw wallet balances without deriving spendable funds; fail-closed live-order capability gate for missing documented idempotency and client-ID reconciliation. |
| Hosted API and worker | `src/atlas_quant/api/`, `migrations/` | Trusted-principal boundary, workspace membership checks, job leasing, cancellation and transcript ordering. |
| Dashboard | `apps/dashboard/` | Local-only APIs, type safety, responsive navigation and browser regressions. |

## Important capability boundaries

- **Market data:** public Binance Spot, public CCXT spot and Alpha Vantage research adapters are present. Data access does not grant commercial, display or redistribution rights. Local/private datasets are excluded from Git.
- **Paper simulation:** the paper engine is a deterministic historical simulator. Its configured fees, slippage and fill points are assumptions, not executable quotes or broker fills.
- **Read-only exchange access:** Binance Spot, Bitget UTA V3 and Quidax GET-only account readers are present. Binance and Bitget expose key-permission metadata; the documented Quidax API does not. The Quidax client therefore cannot prove its bearer token lacks write/withdrawal permission. None of these clients can submit/cancel orders or move funds, and no real account has been connected by Atlas.
- **Live execution:** the repository now contains persistent, human-approved mandate records, a verified audit chain, and a trusted host-side authorization bridge that evaluates the saved mandate against an exact request, pre-trade result and account snapshot. The bridge returns a decision only; it does not submit orders and is not an API/agent tool. There is still no venue-specific order adapter, live-account ledger, production secret manager or trusted production identity middleware. No live order route is production-enabled.
- **Agents:** the Trader role is limited to historical paper simulation. An LLM cannot approve a mandate, modify risk limits or submit live orders.
- **Hosted service:** private API routes require a trusted internal principal. No production OIDC/JWT verification adapter is shipped; private routes fail closed until the host configures one. The worker is a separate process and requires an operator-supplied runtime factory.
- **Dashboard:** the dataset and experiment APIs are local-development routes, not authenticated hosted APIs. Do not expose the dashboard's development API routes remotely.
- **Market scope:** US-equity paper replay has instrument-specific data and evidence gates; crypto spot paper simulation is cash-funded and long-only; FX currently supplies reference rates only and is not enabled for transactions; derivatives are outside the supported scope.

## Reproduce the repository checks

Use Python 3.12+ and Node.js 22.3+.

Python:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev,research,crypto,data,api]"
pytest
ruff check src tests
```

Dashboard:

```bash
cd apps/dashboard
npm install --no-audit --no-fund
npm run typecheck
npm run lint
npm run build
npx playwright install chromium
npm run test:e2e
```

The GitHub Actions workflows mirror these checks: Python tests/lint, dashboard typecheck/lint/build/browser tests, CodeQL for Python and JavaScript/TypeScript, and a full-history Gitleaks scan. Review the workflow run attached to the commit or pull request being assessed; a previous green run is not evidence for a later change.

## Review cautions

- Treat provider, dataset and reviewer statements as claims until independently authenticated.
- Do not use synthetic or illustrative sample data for performance claims.
- Do not infer a verified balance, available buying power, fill, settlement or ownership from a successful API response without reconciling the relevant venue fields and account rules.
- The local SQLite audit hash chain detects ordinary edits; it is not tamper-proof against an actor who can replace the database or rewrite the chain.
- Do not expose private routes or local dashboard data APIs until the documented identity, authorization, tenant-isolation, storage and operations gates are complete.
- Before any live-money pilot, require the E1–E5 gates in the automated V1 roadmap, a separate live ledger, an independently reviewed venue adapter, failure-injection tests and an explicit small-risk canary approval.

Security issues should be reported privately using [SECURITY.md](../SECURITY.md), not in a public issue or pull request.
