# Atlas dashboard architecture — interface preview

## Application

The dashboard is a separate Next.js application under `apps/dashboard`. It does not replace the Python research package and does not contain market-data or Shariah policy logic.

| Layer | Choice | Responsibility |
|---|---|---|
| Web framework | Next.js 16.5.1 App Router | Routing, server-rendered page shell and production build |
| UI language | React 19.3 + TypeScript | Typed interface components |
| Styling | Tailwind CSS 4 | Utility styling foundation and design tokens |
| Component approach | shadcn/ui-compatible local components | Small, inspectable components owned by the repository |
| Icons | Lucide React | Consistent interface icons |
| Financial chart | TradingView Lightweight Charts 5.4 | High-performance interactive chart surface |

## Design direction

Atlas uses an institutional research workspace layout: persistent navigation, restrained typography, clear hierarchy, neutral surfaces, thin borders, accessible contrast and compact data tables. The interface is responsive and includes Overview, Datasets, Experiments, Compliance and Audit sections.

## Integration boundary

This milestone is an interface preview only:

- The Overview chart uses generated synthetic OHLC bars labelled as synthetic. They are not historical or live market data.
- No Python service endpoint is connected.
- No authentication, broker connection, exchange account connection, order API or fund transfer exists in the dashboard.
- Dataset and experiment pages describe existing CLI capabilities but do not claim dashboard persistence or connection status.
- The Compliance section reports the software policy state and clearly distinguishes it from a fatwa or qualified instrument approval.
- Do not publicly deploy private datasets or research artifacts until authentication, authorization, audit logging, provider rights and secure API boundaries are implemented.

## Planned integration

A later backend milestone should expose read-only, authenticated endpoints for dataset inventory, provenance verification, experiment runs and governance evidence. The Python package remains the source of truth for research calculations and policy decisions. The browser should not independently reimplement those decisions.

Live price ingestion, corporate-action adjustments, persisted experiment tracking, and any portfolio or transaction service require separate design and review. No execution service is planned for the current research milestone.

## Validation

Dashboard CI installs the app dependencies and runs TypeScript checking, ESLint and a production Next.js build. The Python CI remains separate and continues to run pytest and Ruff.
