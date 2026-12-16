# Atlas Quant roadmap — January 2027 private beta

**Reviewed:** 16 December 2026  
**Target:** Private beta on 9 January 2027  
**Possible wider beta:** 16 January 2027, only if the private-beta gates pass  
**Product boundary:** Research, historical simulation and paper portfolios. No real-money order routing, custody, deposits, withdrawals or unattended execution.

## Product direction

Atlas is being built as a multi-market quantitative research and portfolio intelligence platform. The system should help a researcher move from market data to validated datasets, reproducible experiments, paper portfolios and explainable evidence.

The long-term platform can include agents and on-chain proof receipts, but the first hosted release must stay narrow and reliable. Backend identity, data isolation and persistent research workflows take priority over a broad agent catalogue or live blockchain transactions.

## Current state — 16 December 2026

### Merged and available

- The Python research engine supports canonical market data, validation, provenance manifests, CSV/Parquet, baseline backtests, LightGBM experiments, walk-forward evaluation and multi-asset portfolio research.
- The paper engine includes deterministic historical replay, a local SQLite ledger, cash reservations, risk limits, instrument policy checks, corporate-action event handling and per-account audit-chain verification.
- US daily-equity readiness checks are wired to the CLI and research-promotion evidence. Split and cash-dividend accounting has implementation and regression coverage.
- The dashboard has its design foundation, responsive mobile navigation, keyboard accessibility, reusable data tables and an improved paper portfolio workspace.
- PRs #44 and #45 are merged. The previous commitment prototype used Base; Atlas is now moving its optional anchoring layer to Solana.
- The last main-branch CI run passed Python tests, Ruff and the previous contract-test job; Solana program CI is introduced in this change.

### Still local-only or not operationally qualified

- The dashboard is not connected to an authenticated multi-user API. Dataset and experiment file APIs remain local-development-only.
- There is no production user authentication, workspace isolation, shared PostgreSQL persistence or private object storage.
- No US-equity data provider has been approved. Provider rights, listing/reference data, calendar coverage and corporate-action history still require genuine evidence.
- The forward equity observer records read-only shadow observations; it does not create paper orders or fills. No genuine end-to-end forward paper-ledger observation is evidenced yet.
- The Solana Anchor program is not deployed. The CLI creates and verifies local bundles only; it does not connect a wallet or submit a transaction.
- No autonomous agent is connected to user funds or execution endpoints.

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
| 4–6 Jan | Read-only agents and Solana devnet preparation | Initial research agents use scoped tools; testnet proof anchoring is optional and does not block core workflows. |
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

### First agents — read-only/research scope

1. **Research Agent:** helps a user select a dataset, request an experiment, monitor the job and explain stored results with source and assumption references.
2. **Quant Agent:** proposes strategy configurations and research experiments, then asks the existing engine to evaluate them. It cannot declare a strategy safe or profitable.
3. **Scout Agent:** monitors approved read-only market-data sources and produces watchlist summaries or research alerts. It must preserve provider/source timestamps and disclose missing data.
4. **Portfolio Agent:** explains saved paper balances, positions, exposure, reservations and simulation history. It cannot submit trades.
5. **Audit Agent:** retrieves recorded decisions and evidence, points out missing or conflicting records, and produces an explanation. It cannot rewrite audit history.

### Independent controls

- Risk limits, paper accounting and policy decisions stay deterministic and server-side.
- An agent may propose a research action; the API validates permissions and input contracts before a job is created.
- The Risk Engine is not an LLM agent. It evaluates proposals independently and fails closed on unknown or stale inputs.
- No agent has direct database credentials, private exchange keys, wallet signing keys or unrestricted network access.
- Human approval is required for policy changes, external publication and any future transaction-capable tool.
- No autonomous live execution, reinforcement-learning execution or agent-to-agent authority escalation is part of the private beta.

## Solana roadmap

Solana is an optional evidence layer, not Atlas's research engine or execution layer.

### Initial program scope

- Keep the existing versioned, domain-separated salted SHA-256 bundle format.
- Move Python proof helpers into the chain-neutral `atlas_quant.proofs` package.
- Use an Anchor/Rust program to derive one PDA per digest and record only the digest, submitter and chain timestamp.
- Keep the payload and salt private and off-chain.
- Use Mollusk for local instruction tests. No deployment or wallet integration is included.

### Program boundaries

- A signer submits a non-zero digest and pays the account rent and transaction fee.
- Anchor account initialization prevents the same digest PDA from being initialized twice.
- The program has no update, delete, close, token, swap, custody, withdrawal or trading instructions.
- An on-chain record does not prove that a research result is correct, profitable, reproducible, lawful to use or independently reviewed.
- The declared program ID is a local-build placeholder. Generate and verify a deployment keypair before any network deployment; never commit a private key.
- A deployed program may remain upgradeable under its upgrade authority. Revoking that authority is irreversible and requires a separate reviewed decision.

### Next Solana steps

1. Build and test the Anchor program locally, including valid writes, zero-digest rejection and PDA derivation.
2. Review the IDL, account layout, program ID and deployment authority.
3. Deploy to Solana devnet only after review, using a dedicated test wallet and an explicitly configured RPC.
4. Add a typed client that checks the cluster and program ID before submitting a user-authorized transaction.
5. Add a read-only receipt verifier for account owner, PDA, digest, submitter and timestamp.
6. Store transaction signatures and account addresses in off-chain receipts and test recovery with private bundles.
7. Keep anchoring optional. Research and paper-portfolio workflows must work without a wallet or blockchain RPC.

Devnet is the only initial deployment target. Mainnet, tokens, custody, gas sponsorship and trading execution are outside this roadmap.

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
- Python tests/Ruff, dashboard typecheck/lint/build/browser tests and relevant contract tests pass on the final release commit.
- No live order route, exchange-private credential, custody, deposit/withdrawal or unattended execution capability is exposed.

## What can slip without blocking private beta

- Solana devnet deployment and wallet integration.
- Agent catalogue beyond the first read-only research/quant workflows.
- Advanced market-news ingestion, predictive agents and strategy search.
- Public APIs, marketplace, mobile app, USSD/SMS, and live execution.
- Solana Mainnet or any production transaction flow.

If a release gate fails, keep the beta private or reduce its supported workflows. Do not weaken data, accounting, security or risk controls to meet a calendar date.
