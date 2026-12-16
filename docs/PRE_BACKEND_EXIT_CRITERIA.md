# Backend start gate: data, accounting and private-beta scope

**Reviewed:** 16 December 2026  
**Private-beta target:** 9 January 2027  
**Decision:** The platform backend foundation may start in parallel with provider qualification. Market-specific equity and other evidence-dependent workflows remain fail-closed until their own evidence gates pass.

## Why the gate has changed

The earlier instruction to delay all backend work until every US-equity data and operational evidence milestone was complete was too broad for the January private-beta plan. It remains correct that Atlas must not encode unverified market-data, calendar, rights or corporate-action assumptions into production workflows.

It is now acceptable to build the generic platform foundation: authentication, workspace isolation, dataset identities, job lifecycle, private artefact storage, experiment metadata and audit-event infrastructure. Keep these contracts provider-neutral and derived from the existing Python domain types.

Do not use backend progress to imply that an equity provider has been approved or that a specific dataset is suitable for customer-facing performance research.

## Current implementation status

### Implemented in the repository

- Canonical Decimal OHLCV market-bar contract and CSV/Parquet import, validation, checksums and manifests.
- Read-only public Binance and CCXT spot adapters plus an Alpha Vantage daily-equity/FX adapter.
- Typed US-listed common-stock, exchange-calendar, data-rights and corporate-action readiness evidence contracts.
- Fail-closed US daily-equity readiness evaluation and CLI wiring. Equity paper simulation verifies the manifest against the exact CSV snapshot, evaluates the readiness evidence, and passes the corporate-action snapshot to the paper runner only when the readiness check passes.
- Typed stock-split, cash-dividend and unsupported-action events.
- Paper-ledger corporate-action application with split unit/price/cost-basis handling, dividend entitlement/payment handling, duplicate protection and audit events, covered by regression tests.
- Research-promotion checks for locked holdout, walk-forward evidence, manifest, rights, corporate actions, dataset readiness, cost sensitivity, benchmark comparison and reproducibility.
- Historical single-instrument and multi-market paper runners with independent pre-trade controls, cash reservations and local audit-chain verification.
- Local-only dataset/experiment dashboard APIs and saved paper-run views. They remain unavailable in production until protected API replacements exist.
- A read-only forward equity observer that records snapshots and shadow strategy weights. It is separate from the paper ledger and does not create paper orders or fills.
- Base proof commitment format and Solidity registry source with Python/Foundry tests. No wallet/RPC adapter or Base deployment exists yet.

The implementation is substantially broader than the previous version of this document described. Existing code and automated tests are not, on their own, proof that a provider's external claims or a dataset's real-world completeness have been independently authenticated.

## Remaining external/data evidence

### Milestone A — provider and usage rights

Status: **open**.

- Confirm the provider's identity, coverage, exchange/instrument identifiers, historical depth, correction policy and corporate-action coverage.
- Obtain written rights for private storage, internal analysis, derived analytics, dashboard display, customer access and redistribution. Treat each use independently.
- Select a provider only after its contract terms match the intended hosted product. Do not infer business use or redistribution from a personal/free plan.
- Preserve raw data separately from adjusted research views and keep immutable checksums for each snapshot.

**Exit evidence:** documented provider decision, retained rights review and one real matched sample containing raw daily bars plus its related corporate-action history. No provider is currently approved.

### Milestone B — reference and calendar evidence

Status: **partially implemented; external qualification open**.

- The readiness evaluator checks an exact XNAS/XNYS common-stock identity, USD daily raw bars, manifest alignment, a versioned exchange calendar, usage-rights claims and corporate-action coverage.
- The contracts and validators are implemented, but external reference-master and calendar claims still require independent source/revision review.
- The evaluator does not authenticate the provider, rights reviewer, instrument reference or calendar source.

**Exit evidence:** versioned reference and exchange-calendar records from selected sources, with documented correction/revision handling and independent review.

### Milestone C — accounting and readiness

Status: **core implementation and automated tests exist; real-provider validation open**.

- Split and cash-dividend contracts and paper-ledger accounting are implemented and tested.
- Raw bars remain the fill-price input; adjusted views must be identified separately.
- Unsupported actions must block rather than be silently ignored.
- US-equity paper simulation requires a verified manifest and passing versioned readiness bundle. Research promotion has a separate evidence gate.
- A software readiness pass is limited to internal research; it does not authenticate external evidence or expand data rights.

**Exit evidence:** compare the implemented accounting against a real provider's split/dividend event history, then reconcile quantities, cost basis, cash, equity and audit events across a real historical sample.

### Milestone D — operational observation and paper reconciliation

Status: **not evidenced with genuine operational inputs**.

- Run the observer using entitled real data and require new forward bars, not repeated baseline snapshots.
- Reconcile provider corrections and corporate-action revisions.
- Run a fresh paper account on a dataset whose provider, rights, calendar, instrument and corporate-action evidence has passed the readiness gate.
- Verify the paper ledger, fills, cash, positions, costs and hash chain.
- Keep all licensed raw data, credentials and private review documents out of Git.

The existing observer is read-only shadow capture. It does not connect to the ledger or produce fills. A forward observer run alone does not satisfy a forward paper-ledger validation.

**Exit evidence:** independently repeatable real-data path from source snapshot through validation, research, paper simulation, ledger reconciliation and audit verification.

## Backend foundation — authorized scope

The first backend release should be one modular FastAPI application. It may proceed while Milestones A–D continue, provided it does not expose unqualified equity data or bypass the existing domain gates.

### Stable platform domains

- Users, workspace memberships and roles.
- Dataset metadata and immutable dataset-version identity.
- Research jobs and their lifecycle.
- Experiment configuration, provenance and result metadata.
- Paper-account identity and references to ledger snapshots/events.
- Audit-event metadata and private artefact references.

### Proposed stack

- FastAPI and Pydantic for typed API boundaries.
- Existing atlas_quant Python package as the source of truth for validation, research, ledger, risk and policy calculations.
- PostgreSQL for structured shared state.
- SQLAlchemy 2.x and Alembic for persistence and versioned migrations.
- Private object storage for licensed datasets and run artefacts; do not store large file contents as database rows.
- A separate Python worker for long-running jobs. Start with a simple database-backed job lifecycle; add Redis/message broker only after throughput or operational evidence requires it.
- Next.js dashboard as a client of the authenticated API.

### Backend security requirements

- Authenticate every private request and authorize it against the workspace/object being accessed.
- Enforce tenant/workspace filtering in service/repository methods, not only in the UI.
- Test cross-user and cross-workspace reads, writes and object-storage access.
- Use signed, short-lived object access where required; do not expose filesystem paths.
- Store immutable source checksums and run identities.
- Keep audit events append-only from the application role; privileged database administration remains a separate trust boundary.
- Test backup restoration and worker/API restart recovery.
- Do not expose current localhost-only dashboard routes.
- No broker/exchange-private API, wallet signing key, order route, custody or funds-transfer service.

### Backend start sequence

1. Freeze API contracts around existing Python types and dataset/run identities.
2. Add authentication, users, workspaces and authorization tests.
3. Add PostgreSQL migrations and repositories for datasets, jobs and experiments.
4. Add private object storage and immutable artifact references.
5. Add a separate worker that invokes the existing Python research engine.
6. Persist paper account snapshots, orders, fills and audit-event references only after the persistence semantics are tested against the existing ledger.
7. Connect the dashboard to the API and remove its dependence on local filesystem endpoints for hosted use.

The hosted beta may exclude US-equity workflows whose provider or real-data readiness evidence remains open. Do not loosen the current fail-closed checks to make a demo appear complete.

## How this affects the January 9 private beta

The backend can be implemented in parallel with real-data qualification. The beta must still pass authentication, workspace isolation, persistence, research-job, paper-account, audit and backup gates.

The following do not have to be complete for a private research/paper beta, provided they remain clearly disabled or scoped out:

- Base Sepolia deployment and user wallet integration.
- Agent catalogue beyond scoped read-only research assistance.
- A selected commercial US-equity data provider where rights have not been agreed.
- FX transaction simulation, derivatives and all live execution.
- Public APIs or marketplace access.

If the data or operational gates remain open on 9 January, narrow the supported beta instruments and workflows. Do not expose an unverified data feed, claim external evidence has been authenticated, or treat a test fixture as operational sign-off.
