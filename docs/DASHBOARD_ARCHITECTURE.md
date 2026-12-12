# Atlas dashboard architecture

## Product role

The dashboard is the analyst-facing workspace for Project Atlas. It presents data readiness, quantitative research results and governance evidence. The Python research package remains the source of truth for data validation, backtesting, model evaluation and policy decisions.

The dashboard is not a brokerage terminal. The product boundary remains research-only: no broker credentials, order endpoints, leverage, short selling, derivatives, fund movement or transaction execution.

## Application structure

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
| /datasets | Data source adapters, data rights and provenance requirements | Describes Python CLI capabilities; no dataset inventory |
| /experiments | Available backtest and model-evaluation methods | No persisted run history or result artefacts |
| /compliance | Draft software policy and instrument-review boundary | No authenticated adviser workflow |
| /audit | Dataset and research evidence requirements | No append-only event store |

## Data and visualisation rules

1. Never display synthetic prices, invented returns, simulated portfolio balances or placeholder model performance as if they were real Atlas results.
2. Every future chart or metric must identify its dataset or experiment, selected time range, currency/unit, source and retrieval/evaluation timestamp where applicable.
3. A chart must be paired with an accessible table or equivalent text summary.
4. Charts must not rely on colour alone to communicate positive/negative or approved/review-required status.
5. Performance reporting must show the assumptions that affect interpretation: fees, slippage, benchmark, date range, adjustment policy and validation split.
6. Missing data is shown as missing or not connected, never silently converted to zero.

## Integration boundary

The current interface is an honest preview:

- No Python service endpoint is connected.
- No authentication or role-based authorization is implemented.
- No live market feed, broker account, order API or fund-transfer service is connected.
- Dataset and experiment pages do not claim that local CLI imports or run histories are visible in the browser.
- The software policy is not a fatwa and does not independently approve instruments.
- The dashboard must remain behind authenticated access before it contains private research or user data.

## Planned integration sequence

1. Add authenticated, read-only endpoints for dataset inventory, manifest verification and data-quality results.
2. Add experiment-run persistence and read-only result retrieval.
3. Add result pages with equity/benchmark series, drawdown, rolling metrics, fold diagnostics and configuration/assumption disclosures.
4. Add instrument-specific governance evidence with review scope, reviewer identity, effective date, expiry, source documents and explicit unresolved states.
5. Add append-only, access-controlled audit events covering dataset changes, experiment lifecycle and governance decisions.

The browser must not independently reimplement Python research calculations or Shariah policy rules. Any future execution capability is outside the scope of this product roadmap and requires separate approval and architecture review.

## Validation

Dashboard CI runs TypeScript checking, ESLint and a production Next.js build. Python CI independently runs pytest and Ruff. Before a production deployment containing private data, add authentication, authorization, secure API boundaries, audit logging, dependency locking, backup and recovery, and a documented data-retention policy.
