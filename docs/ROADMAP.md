# Atlas Quant roadmap — January 2027 private beta

> **Current direction update — 24 December 2026:** The owner has changed the V1 target to include personal-account automated live trading under a human-approved, deterministic trading mandate. The older 16 December roadmap and 20 December per-order-approval addendum are historical implementation context, not the current product boundary. Current scope and release gates are defined in [AUTOMATED_V1_ROADMAP.md](AUTOMATED_V1_ROADMAP.md). Do not enable live execution until its E1–E5 gates pass.

**Reviewed:** 16 December 2026 (historical baseline)  
**Original target:** Private beta on 9 January 2027 (not a commitment to bypass the new gates)  
**Product boundary now:** single-owner personal account, bounded mandate-driven automation; later multi-user access only after production security gates.

## Product direction

Atlas is a multi-market quantitative research and portfolio intelligence system. US equities remain the primary research market. A single Nigerian SEC-registered crypto venue may be used as the first personal-account execution pilot if the owner confirms the account. Strategy automation is deterministic and mandate-bounded; LLM agents do not approve or control live execution.

There is no blockchain dependency. Custody, deposits, withdrawals, transfers, leverage, margin, short sales and derivatives remain out of scope. Public multi-user access is deferred until hosted identity, authorization, tenant isolation, private storage, monitoring, data rights and legal review pass.

## Current implementation status — 24 December 2026

### Implemented

- Canonical market data, validation, provenance manifests, CSV/Parquet, research backtests, LightGBM experiments, walk-forward evaluation and portfolio research.
- Local paper engine with cash reservations, risk/policy checks, historical replay, corporate-action accounting and audit verification.
- Market data adapters for public Binance Spot, public CCXT spot, and Alpha Vantage equity/FX data (with documented corporate-action and licensing limitations).
- Provider-neutral live execution contracts: immutable order fingerprints, human approval per order, kill switch, idempotent submission, partial-fill reconciliation, cancellation and hash-chained audit evidence.
- Workspace-scoped agent sessions and durable jobs with host-provided runtime factory.
- The paginated Binance Spot historical downloader, deterministic trading-mandate authorization contract, persistent workspace-scoped mandate approval/revocation API, and read-only Binance Spot / Bitget UTA V3 account clients are present on `main`. Mandates are explicitly approved by an authenticated workspace owner/admin, fingerprinted, and recorded in a hash-chained event history. The exchange clients use signed GET requests for account and key-permission reads only; they do not create or cancel orders or transfer funds.

### Not yet production-qualified

- No US-equity market-data provider or commercial data rights has been approved. Stable point-in-time instrument reference, exchange calendar and complete corporate-action evidence remain required.
- Binance Spot and Bitget UTA V3 read-only clients are present on `main`, but no real account has been connected or verified by Atlas. No venue-specific order-submission adapter for either venue has been implemented.
- Persistent mandate approval/revocation records now exist, but they are not yet consumed by the order-authorization/submission path. No order-automation worker is implemented.
- No separate live-account ledger or broker account/position/fee reconciliation is implemented.
- No production credential manager or server-side trade API is deployed.
- Neon Managed Better Auth JWT verification and allowlisted Atlas identity provisioning are implemented in source. Hosted PostgreSQL deployment, private object storage, authenticated dataset/research/execution APIs, worker supervision and production dashboard integration remain open; the Auth verifier still needs branch-specific deployment configuration.
- No autonomous LLM agent can reach live execution. The Trader agent remains a paper-simulation tool.

## Immediate data workflow

The new downloader saves raw venue-specific Binance Spot candles locally under .atlas/datasets/ and generates a checksum manifest. That folder is ignored by Git. Keep all data outside source control. The manifest records rights as unverified; it does not prove licensing. See the automated V1 roadmap for the personal-use boundary, the US equity provider gate, and the end-to-end data acceptance steps.

## Delivery order

1. Complete paginated BTC/USDT history capture; validate and verify its manifest; repeat for ETH/USDT only after BTC passes.
2. Complete historical research acceptance using the same dataset checksum from ingestion through backtest, walk-forward evaluation and paper replay.
3. Integrate the persistent human-approved mandate repository with deterministic order authorization and a separate automated submission path without weakening the current per-order approval path.
4. Connect Binance Spot and Bitget UTA V3 in read-only mode, verify their API key scopes, then select one venue for a trade-only adapter with no withdrawal/transfer capability.
5. Build a separate live ledger and reconcile actual orders, executions, fees and balances.
6. Complete venue failure testing, kill-switch drills, controlled canary and operating procedures.
7. Complete hosted security gates before inviting multiple users or exposing customer accounts.

The detailed gate definitions are in [AUTOMATED_V1_ROADMAP.md](AUTOMATED_V1_ROADMAP.md). A missed date narrows scope; it does not justify bypassing a gate.

## Historical roadmap record

The original private-beta proposal was an invited researcher beta: sign in to an isolated workspace; register and validate datasets; run persistent research jobs; inspect saved experiments; create historical paper simulations; and review risk decisions, simulated fills and audit evidence. This remains a useful hosted research milestone, but it is not the complete new personal V1 target.

The Next.js dashboard remains a client for authenticated APIs and must not calculate financial, risk or policy decisions. The backend remains a modular FastAPI application over the existing Python domain engine, PostgreSQL/SQLAlchemy/Alembic for hosted persistence, private object storage for dataset and run artefacts, and a separately supervised worker for long-running research and execution jobs. Every object and operation must be scoped to an authenticated workspace.

Agents remain an orchestration layer over Atlas services. Scout reads approved market feeds; Quant proposes strategy hypotheses; Research requests reproducible evaluations; Trader remains restricted to the historical paper runner until a separate explicit capability is reviewed; Portfolio reads account and simulation data; Audit reads recorded decisions and evidence. No agent has direct database credentials, exchange secrets, wallet keys, or authority to change live risk limits.

## Original V0.1 live execution foundation — 20 December 2026

The original V0.1 addition implemented provider-neutral execution contracts with explicit human approval before every live order. It included a broker adapter protocol for submit, fetch/reconcile and cancel; immutable order proposal fingerprints bound to deterministic compliance and risk decisions; per-order human approval with short expiry and a workspace kill switch; stable client order IDs and fail-safe unknown-submission reconciliation; partial-fill reconciliation; append-only hash-chained order/halt events; and workspace-scoped closed-trade memory.

This is foundation code only. It is not a concrete venue adapter, account sync, mandate automation, hosted execution service, live ledger or production credential system. The new V1 direction adds mandate-level human authorization, but the per-order foundation remains the active path until the separate mandate integration is implemented and tested.
