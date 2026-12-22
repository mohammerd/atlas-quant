# Atlas research release plan — 22–27 December 2026

## Objective

Complete and verify the **local, research-first workflow** from a real, rights-cleared dataset through validation, reproducible research, walk-forward evaluation, historical paper simulation and an inspectable audit record.

This is not a commitment to finish the hosted multi-user product or enable real-money execution this week. Those are separate release tracks. No synthetic dataset, sample fixture, provider response, policy pass or paper fill may be presented as live market evidence or a real trade.

## Acceptance contract

A release candidate is complete only when all of the following are true:

1. A clean environment can install the project and run the full Python test suite and Ruff.
2. A non-synthetic dataset is used for the acceptance run. Its source, retrieval time, venue/instrument, timestamp range, checksum, data rights and known limitations are recorded. If rights cannot be verified, keep the dataset private and do not claim commercial-use clearance.
3. The dataset passes schema, timestamp, duplicate, OHLC, staleness and instrument-specific readiness checks.
4. The research run records the exact dataset identity/checksum, strategy/configuration, code revision, assumptions, cost settings, evaluation window and units.
5. Strategy evaluation includes chronological separation, walk-forward or out-of-sample validation, a baseline comparison and realistic fee/slippage assumptions. A successful test is not evidence of a profitable strategy.
6. A supported historical paper simulation uses the same qualified dataset and existing deterministic risk/policy gates. Its saved ledger, fills, cash reservations and audit chain can be inspected and verified.
7. The dashboard labels the environment as a local research preview and does not invent current prices, connected accounts, results, provider health or approval status.
8. The final GitHub commit has green Python CI and Dashboard CI, including browser tests.

## Day-by-day execution

### 22 December — integrity and safety fixes

- Bind pre-trade decisions to a SHA-256 fingerprint of every field in the exact OrderIntent evaluated by the gates.
- Reject proposals and submissions where the evaluated intent does not match the requested order.
- Accept a broker receipt whose venue event time predates Atlas's local timeout update, while still enforcing monotonic venue receipt time and local update time.
- Renew agent-job leases in a background heartbeat during long provider/tool calls.
- Make AFAB numeric references and evidence allowlists task-owned; require explicit cash funding and explicit absence of financing/short-selling flags.
- Add adversarial regression tests for each defect.

### 23 December — remove misleading status and configuration claims

- Keep synthetic fixtures explicitly labelled as demo/test-only.
- Distinguish code-level adapter availability from an actual live connection or verified data entitlement.
- Derive dashboard inventory counts from the declared adapter/workflow lists; display no connected feeds or broker accounts as explicit absence, not as a live health metric.
- Update README and roadmap language to match the API, worker, dashboard and live-execution code that is actually present.
- Review credentials, logs, environment examples and localhost-only endpoints. No secrets belong in source control.

### 24 December — qualify the data input

- Choose one supported spot dataset or another explicitly supported instrument workflow.
- Capture source and retrieval evidence; check applicable provider terms and redistribution/retention rights.
- Validate exact symbol, venue, quote currency, timeframe, timestamp range, gaps, duplicates, stale bars and OHLC consistency.
- For US equities, do not use raw unadjusted daily data for return comparisons across splits/dividends without complete, verified corporate-action adjustment.
- Do not use generated synthetic prices as research evidence.

**Gate:** If source rights, completeness or instrument evidence cannot be verified, narrow the acceptance run to an internal demonstration and report the limitation. Do not manufacture evidence to pass the gate.

### 25 December — validate research quality

- Run reproducible baseline backtests on the qualified dataset.
- Run walk-forward/out-of-sample evaluation with purged chronological boundaries.
- Compare against a simple benchmark and a cash baseline.
- Record fees, slippage, turnover, exposure, drawdown, volatility, sample size and all assumptions.
- Check for look-ahead, survivorship, leakage, overfitting, parameter fishing and unrealistic fill assumptions.
- Do not select or advertise a strategy based only on its best in-sample return.

### 26 December — complete the research-to-paper path

- Run dataset registration/validation, research, saved experiment inspection and historical paper replay using the same input identity.
- Verify cash accounting, reservations, fills, rejected orders, risk decisions and the hash chain.
- Verify repeatability from a clean workspace and document the exact commands and outputs.
- Exercise mobile and desktop dashboard paths; confirm missing/invalid/empty/failed data remains explicit.
- Keep agents limited to approved research and paper tools. Do not expose broker submission to an agent.

### 27 December — release candidate and decision

- Re-run all Python tests, Ruff, TypeScript, ESLint, production dashboard build and Playwright browser tests.
- Review all changed files and dependency/license notices.
- Verify that the docs, UI and actual code agree.
- Publish a release-candidate report with the dataset fingerprint, code revision, test evidence, known limitations and unresolved blockers.
- If any required gate is red or lacks evidence, do not label the research release complete.

## Not included in this week's research release

- Production OIDC/JWT token verification and public hosted user access.
- Hosted PostgreSQL deployment, private object storage, backup/restore, monitoring and worker supervision.
- Authenticated hosted dataset/experiment/paper APIs and dashboard agent chat.
- A concrete broker/venue adapter, live account balances, separate live-account ledger, live credential manager or production order routing.
- AFAB's independent sealed holdout, external task harness, model baselines, Kaggle adapter or public leaderboard.

These remain separate work. The live-execution interfaces currently in the repository are groundwork only and must stay disabled for real accounts.

## Final truth statement

A completed week means Atlas can reliably reproduce a documented research and historical paper-simulation workflow on qualified data. It does **not** mean that Atlas has found a profitable strategy, has independently validated a financial edge, is ready for outside customers, or can trade real funds safely.
