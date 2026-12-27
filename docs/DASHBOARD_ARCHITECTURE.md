# Atlas dashboard architecture

## Product role

The dashboard is the analyst-facing workspace for Project Atlas. It presents data readiness, quantitative research results and governance evidence. The Python research package remains the source of truth for data validation, backtesting, model evaluation and policy decisions.

The dashboard is not a brokerage terminal. The product boundary remains research-only: no broker credentials, order endpoints, leverage, short selling, derivatives, fund movement or transaction execution.

## Application structure

The web application is maintained in the separate [atlas-quant-web repository](https://github.com/mohammerd/atlas-quant-web), not inside this backend repository. It has an independent Vercel project and communicates with FastAPI through the versioned `/api/v1` API.

| Layer | Choice | Responsibility |
| --- | --- | --- |
| Web framework | Next.js App Router | Routing, server-rendered page shell and production build |
| UI language | React + TypeScript | Typed interface components |
| Styling | Tailwind CSS 4 with local design tokens | Layout, responsive behaviour, surface and typography system |
| Component approach | Repository-owned components | Small, inspectable components maintained with the application |
| Icons | Lucide React | Consistent interface iconography |
| Financial charting | Lightweight Charts package retained for a later verified-data view | Charting only after the read-only research API can supply real, provenance-linked series |

## Design direction

Atlas uses a restrained institutional research workstation style:

- A dark navigation rail separates global workspace navigation from the light analytical canvas.
- The content area uses clear hierarchy, compact panels and aligned data layouts rather than a grid of ornamental cards.
- Primary body text is 14px; dense labels and metadata are generally 11–12px. Text contrast and keyboard focus are treated as functional requirements.
- Statuses use explicit words and icons, not colour alone.
- Navigation and status language distinguish local preview, CLI capability, dashboard integration, data verification and qualified review.
- Mobile layouts reorganize the workflow rather than compressing a desktop terminal into a narrow viewport.

## Current routes

| Route | Purpose | Current connection state |
| --- | --- | --- |
| / | Research overview and current integration boundary | Static product status; no dashboard API |
| /datasets | Data source adapters, data rights and provenance requirements | Local metadata inventory; localhost-only development API |
| /experiments | Saved backtests, ML test runs, configurations and diagnostics | Local JSON run artefacts; localhost-only development APIs |
| /compliance | Draft software policy and instrument-review boundary | No authenticated adviser workflow |
| /audit | Per-run paper ledger integrity status and audit boundaries | Local paper hash-chain evidence is available through saved runs; no central workspace event timeline |

## Data and visualisation rules

1. Never display synthetic prices, invented returns, simulated portfolio balances or placeholder model performance as if they were real Atlas results.
2. Every future chart or metric must identify its dataset or experiment, selected time range, currency/unit, source and retrieval/evaluation timestamp where applicable.
3. A chart must be paired with an accessible table or equivalent text summary.
4. Charts must not rely on colour alone to communicate positive/negative or approved/review-required status.
5. Performance reporting must show the assumptions that affect interpretation: fees, slippage, benchmark, date range, adjustment policy and validation split.
6. Missing data is shown as missing or not connected, never silently converted to zero.

## Integration boundary

The frontend and backend are separate applications:

- Neon Managed Better Auth sign-in, sign-up, email OTP verification and the Auth proxy run in the web application.
- The frontend obtains a short-lived bearer token and sends it to the independent FastAPI backend. The backend verifies the JWT using its own branch-specific Neon Auth JWKS configuration and applies the allowlist and workspace authorization rules.
- The frontend API base origin is configured by `NEXT_PUBLIC_ATLAS_API_URL`; it must not contain the `/api/v1` suffix.
- The backend connects to Neon PostgreSQL. The browser and frontend do not receive a database URL or direct database credentials.
- The Datasets page still reads a metadata-only local inventory through a frontend route that is development-only.
- Research CLI commands save per-run JSON artefacts under `.atlas/runs`. The Experiments and Paper pages can read bounded local artefacts only in development.
- The local inventory and experiment routes have no authentication or authorization and remain disabled in deployed environments.
- The frontend does not expose broker credentials, order-submission routes or fund-transfer capabilities. The current backend stores trading mandates and authorization evidence but does not submit live orders.
- The software policy is not a fatwa and does not independently approve instruments.

## Planned integration sequence

1. Replace the local-only dataset inventory endpoint with authenticated, role-aware read-only access before exposing private metadata outside localhost. The Python CLI currently generates the inventory report and validates manifests.
2. Replace local experiment artefact reads with authenticated, role-aware read-only result retrieval and durable shared storage.
3. Add result pages with equity/benchmark series, drawdown, rolling metrics, fold diagnostics and configuration/assumption disclosures.
4. Add instrument-specific governance evidence with review scope, reviewer identity, effective date, expiry, source documents and explicit unresolved states.
5. Add append-only, access-controlled workspace audit events covering dataset changes, user actions, experiment lifecycle and governance decisions. Per-run SQLite chain verification is not a substitute for this service.

The browser must not independently reimplement Python research calculations or Shariah policy rules. Any future execution capability is outside the scope of this product roadmap and requires separate approval and architecture review.

## Validation

Web CI in the separate frontend repository runs TypeScript checking, ESLint, a production Next.js build and browser regression tests. This backend repository independently runs Python tests and Ruff. Before a production deployment containing private data, add authentication, authorization, secure API boundaries, audit logging, dependency locking, backup and recovery, and a documented data-retention policy.
