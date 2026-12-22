# Atlas Quant roadmap — January 2027 private beta

**Reviewed:** 16 December 2026  
**Target:** Private beta on 9 January 2027  
**Possible wider beta:** 16 January 2027, only if the private-beta gates pass  
**Product boundary:** Research, historical simulation and paper portfolios. No real-money order routing, custody, deposits, withdrawals or unattended execution.

## Product direction

Atlas is being built as a multi-market quantitative research and portfolio intelligence platform. The system should help a researcher move from market data to validated datasets, reproducible experiments, paper portfolios and explainable evidence.

The platform will add specialised agents over the existing research and paper engines. There is no blockchain dependency in the current product direction; identity, data isolation, persistent research workflows and auditable paper simulations take priority.

## Current state — 16 December 2026

### Merged and available

- The Python research engine supports canonical market data, validation, provenance manifests, CSV/Parquet, baseline backtests, LightGBM experiments, walk-forward evaluation and multi-asset portfolio research.
- The paper engine includes deterministic historical replay, a local SQLite ledger, cash reservations, risk limits, instrument policy checks, corporate-action event handling and per-account audit-chain verification.
- US daily-equity readiness checks are wired to the CLI and research-promotion evidence. Split and cash-dividend accounting has implementation and regression coverage.
- The dashboard has its design foundation, responsive mobile navigation, keyboard accessibility, reusable data tables and an improved paper portfolio workspace.
- PRs #44 and #45 delivered dashboard navigation and reusable table foundations.
- The API includes identity/workspace schemas, workspace-scoped agent-session and durable-job endpoints, and a separate worker entrypoint. Trusted OIDC/JWT verification middleware, hosted dataset/research/paper APIs, worker deployment and operator runtime configuration remain incomplete; private routes fail closed until identity middleware is installed.

### Still local-only or not operationally qualified

- The dashboard is not connected to an authenticated multi-user API. Dataset and experiment file APIs remain local-development-only.
- There is no production user authentication, workspace isolation, shared PostgreSQL persistence or private object storage.
- No US-equity data provider has been approved. Provider rights, listing/reference data, calendar coverage and corporate-action history still require genuine evidence.
- The forward equity observer records read-only shadow observations; it does not create paper orders or fills. No genuine end-to-end forward paper-ledger observation is evidenced yet.
- Atlas has no blockchain, wallet, RPC or on-chain transaction dependency. Research and paper workflows run off-chain.
- The local specialist-agent runtime has a configurable provider, role-scoped domain tools, reproducible backtests and a gated historical crypto spot paper-simulation path. Authenticated hosted integration, dashboard agent chat, persistent workspace-scoped simulation discovery and continuous forward paper trading remain open.
- No autonomous agent is connected to user funds or live execution endpoints.

## Release scope for 9 January

The private beta should let an invited researcher:

1. Sign in and work inside an isolated workspace.
2. Upload or register a dataset and inspect validation, provenance and rights status.
3. Submit a supported research job and track it from queued to completed or failed.
4. Open a saved experiment and inspect metrics, configurations, assumptions and source-dataset identity.
5. Create or inspect historical paper simulations and portfolio records.
6. See risk/policy decisions, simulated fills and audit evidence.
7. Revisit saved work after signing out and back in.

The hosted release must use authenticated APIs and private storage. It must not expose current localhost-only file routes. It must not invent prices, run results, balances, provider rights or approvals.

**Market posture:** cash-funded crypto spot research and paper simulation remain enabled by the current policy. Equity workflows remain subject to their exact-instrument readiness and evidence requirements. FX transaction simulation remains disabled. Margin, leverage, short selling and derivatives remain out of scope.

## Delivery schedule

The dates are targets. A missed milestone narrows the beta scope; it does not justify bypassing security, accounting or data checks.

| Dates | Workstream | Exit condition |
| --- | --- | --- |
| 16–20 Dec | Frontend close-out | Dashboard journeys, empty/error states, responsive checks and CI are stable. |
| 21–25 Dec | Backend foundation | FastAPI app, PostgreSQL, migrations, authentication boundary, workspace ownership and API contracts are in place. |
| 26–30 Dec | Research persistence | Dataset metadata/uploads, job lifecycle, experiment artefacts and paper-account persistence work through authenticated services. |
| 31 Dec–3 Jan | Frontend/backend integration | The dashboard uses the API; saved state is private, durable and isolated between users. |
| 4–6 Jan | Agent runtime and paper-simulation tools | Introduce scoped agent roles, registered tools and a Trader role limited to the existing deterministic paper simulators. |
| 7–8 Jan | Release hardening | Security review, backups/restore, monitoring, rate limits, access checks and private-beta walkthrough pass. |
| 9 Jan | Private beta target | Invited users can complete the core research-to-paper workflow without local filesystem access. |
| 16 Jan | Possible wider beta | Only after private feedback, operational stability and remaining release gates are reviewed. |

## Frontend work

PR #44 delivered mobile navigation hardening, keyboard focus containment, Escape dismissal, focus restoration, a skip-to-content link and Playwright coverage.

PR #45 delivered reusable table sorting/pagination and clearer local paper-portfolio presentation. Remaining frontend work should focus on completing the real user journeys rather than adding decorative components:

- Finish experiment configuration and run-detail flows.
- Make paper portfolios and multi-market results easy to inspect without combining independent historical replays.
- Extend browser tests across datasets, experiments, paper details, theme switching and critical mobile widths.
- Make loading, empty, failed, disabled and permission-denied states consistent.
- Keep all calculations and policy decisions in the Python service, not React.

## Backend architecture

Start with a **modular FastAPI application**, not a fleet of microservices.

| Layer | Initial choice | Responsibility |
| --- | --- | --- |
| API | FastAPI + Pydantic | Authenticated request/response boundary and typed validation. |
| Domain engine | Existing atlas_quant Python package | Market data, research, paper accounting, risk and policy calculations. |
| Database | PostgreSQL | Users, workspaces, memberships, dataset metadata, jobs, run metadata, paper accounts and audit-event metadata. |
| Persistence | SQLAlchemy 2.x + Alembic | Typed repositories and versioned schema migrations. |
| Private artefacts | Private object storage | Dataset snapshots, proof bundles where appropriate, and immutable run artefacts. |
| Worker | Separate Python worker process | Long-running validation, backtests and model experiments. Start with a small job table/worker; add Redis or a message broker only when measured need justifies it. |
| Web client | Existing Next.js dashboard | Calls the API; never makes financial, risk or policy decisions. |

The first service areas should be:

- Identity and workspaces: user identity, membership, roles and ownership checks.
- Datasets: upload/registration, immutable version identity, checksums, validation and provenance metadata.
- Research jobs: idempotent job creation, status, cancellation where safe, logs and result pointers.
- Experiments: saved configuration, code revision, source dataset IDs, metrics and result artefacts.
- Paper portfolios: historical paper accounts, orders, fills, balances, positions and risk decisions.
- Audit: append-only events with actor, workspace, timestamp, action and relevant object IDs.

Every query and object-storage operation must be scoped to the authenticated user/workspace. Add cross-workspace access tests before inviting external users. Keep private datasets and run results out of public URLs and client-visible filesystem paths.

The backend may be built in parallel with provider qualification, but market-specific workflows must remain fail-closed until their evidence is complete. Use provider-neutral typed contracts; do not hard-code an unselected provider or claim unverified data rights.

## Agent roadmap

Agents are an orchestration layer over existing Atlas services. They are not substitutes for the deterministic research, accounting or risk engines.

### Initial agent roles — scoped research and paper simulation

1. **Scout Agent:** monitors approved read-only market-data sources and produces instrument and market-condition observations with provider timestamps and missing-data disclosures.
2. **Quant Agent:** proposes strategy configurations and research hypotheses, then requests evaluation through the existing research engine. It cannot label a strategy safe or profitable without evidence.
3. **Research Agent:** selects approved datasets, requests supported backtests or walk-forward experiments, and explains saved results with source and assumption references.
4. **Trader Agent:** can request a historical crypto spot paper simulation through a narrowly registered adapter to the existing paper runner. It cannot set risk or policy configuration, supply its own review evidence, write directly to the ledger, bypass either gate, or access a live order route.
5. **Portfolio Agent:** reads paper balances, positions, exposure, reservations and simulation history. It cannot alter account state.
6. **Audit Agent:** retrieves recorded decisions and evidence, identifies missing or conflicting records, and explains them. It cannot rewrite audit history.

### Independent controls

- Risk limits, paper accounting and policy decisions stay deterministic and server-side.
- An agent may propose a research action; the API validates permissions and input contracts before a job is created.
- The Risk Engine is not an LLM agent. It evaluates proposals independently and fails closed on unknown or stale inputs.
- No agent has direct database credentials, private exchange keys, wallet signing keys or unrestricted network access.
- Human approval is required for policy changes, external publication and any future transaction-capable tool.
- No autonomous live execution, reinforcement-learning execution or agent-to-agent authority escalation is part of the private beta.

## Blockchain policy

Blockchain integration is intentionally out of scope. Atlas has no chain selection, wallet connection, RPC dependency, smart contract, token or on-chain execution path. Dataset provenance, experiment artefacts, portfolio accounting and audit records remain off-chain.

Reconsider an optional proof-anchoring adapter only when a concrete user requirement justifies its operational, privacy and security costs. Any future adapter must remain independent of research execution and must not be required for the product to work.

## Private-beta acceptance gates

All must pass on the release candidate:

- Authentication and server-side authorization protect every private API and artefact.
- Automated tests prove one workspace cannot read or mutate another workspace's datasets, jobs, experiments or paper accounts.
- Dataset bytes and metadata have immutable version/checksum identity; access follows provider rights and workspace roles.
- Job creation is idempotent and job status survives worker/API restarts.
- Experiment records retain source dataset, configuration, code revision, evaluation window, units and assumptions.
- Paper accounting remains cash-funded and reconciles balances, reservations, fills, positions and audit events.
- Independent deterministic risk/policy checks cannot be bypassed by the UI or an agent.
- Backups are configured and a restore is tested.
- Rate limits, error handling, secrets, logs and data-retention behaviour are reviewed.
- Python tests/Ruff, dashboard typecheck/lint/build/browser tests and agent permission tests pass on the final release commit.
- No live order route, exchange-private credential, custody, deposit/withdrawal or unattended execution capability is exposed.

## What can slip without blocking private beta

- Any optional blockchain proof anchoring or wallet integration.
- Authenticated hosted agent endpoints, dashboard agent chat, persistent orchestration across restarts and continuous forward paper trading.
- Advanced market-news ingestion, predictive agents and strategy search.
- Public APIs, marketplace, mobile app, USSD/SMS, and live execution.

If a release gate fails, keep the beta private or reduce its supported workflows. Do not weaken data, accounting, security or risk controls to meet a calendar date.

## V0.1 live execution direction — 20 December 2026

This addendum supersedes earlier roadmap statements that categorically exclude live order routing from the Atlas product direction. The user-selected V0.1 mode is **provider-agnostic execution with explicit human approval before every live order**. It does not authorize automatic agent trading.

The first implementation milestone introduces:
- provider-neutral broker adapter protocol (submit, fetch/reconcile, cancel);
- immutable order proposal fingerprint bound to the existing deterministic compliance and risk decision;
- human approval, short approval expiry and a workspace-scoped persistent kill switch;
- stable client order IDs, idempotency expectations, partial-fill/reconciliation states and fail-safe handling of uncertain submissions;
- append-only hash-chained order and halt events;
- workspace-scoped closed-trade memory primitives and AFAB deterministic task evaluation.

The V0.1 branch does not yet contain a concrete venue adapter or route live orders. It does not yet integrate a broker account snapshot into RiskContext, a separate live-account accounting ledger, authenticated execution API, production PostgreSQL repository, credential manager or operational monitoring. Those are release blockers before real-money use. The current implementation is foundation code and adapter contracts only.

All existing transaction boundaries remain unchanged: cash-funded spot only, long-only, no borrowing, leverage, margin, short selling, interest/swap charges or derivatives. No base chain or other blockchain is required. Live balances and fills must be reconciled in a separate live-account ledger, not written into the paper ledger. Agent profiles and tools remain research/paper only; human approval and host-side controls remain mandatory for live execution.

AFAB's initial implementation includes deterministic checks for temporal integrity, numeric reasoning, evidence references, risk/policy boundaries, approval/idempotency and workspace-scoped memory provenance. The Kaggle SDK adapter, independent sealed holdout data, public leaderboard, and opt-in live-account test track remain future work. Benchmark scoring must be independent of the Atlas production execution path.
