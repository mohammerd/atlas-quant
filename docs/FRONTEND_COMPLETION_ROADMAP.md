# Frontend completion roadmap

**Status:** Design foundation, mobile navigation/accessibility, reusable tables and paper-workspace improvements are merged; final workflow QA and authenticated API integration remain.  
**Scope:** Next.js dashboard in the separate `atlas-quant-web` repository  
**Product boundary:** Research, historical simulation and portfolio analysis only. This roadmap does not authorize live trading or money movement.

## Design-system decision

Use a selectively adopted, open-source stack rather than installing a monolithic dashboard template:

- **shadcn/ui conventions** for locally owned, composable React components. Components are copied into the repository and can be reviewed and customized.
- **Radix UI primitives** for keyboard navigation, focus management, menus and other accessible interaction behaviour.
- **Tailwind CSS 4** for design tokens and utility styling.
- **Lucide React** as the single icon family. Keep icons consistent in size and stroke weight; do not mix several icon packs.
- **next-themes** for system-aware appearance, explicit light/dark selection and local preference persistence.

Radix Primitives is MIT licensed; Lucide is ISC licensed. Review notices and exact transitive dependency licences again before the public open-source release. The project retains its own design language: graphite navigation, a calm neutral canvas, teal action accents, high-contrast typography and compact data-rich layouts.

## Phase 1 — visual foundation

This phase establishes the design tokens, accessible theme controls, button variants and shared shell styling. It is complete when:

- System, Light and Dark are selectable from the top bar.
- System is the default and the preference is stored locally.
- All major dashboard surfaces remain readable in both themes.
- Menus support keyboard navigation and focus management.
- Buttons, cards, badges, tables, focus states and reduced-motion behaviour follow shared tokens.
- Existing research, dataset and paper-run behaviour is unchanged.

## Phase 2 — shared interaction components

Build the components needed by real workflows, then replace page-specific duplicates:

- Buttons, icon buttons, badges, tooltips, dialogs, dropdowns and confirmation sheets.
- Searchable selects, date-range controls, numeric inputs and form validation.
- Tabs, reusable table sorting and pagination with keyboard-accessible headers, page-size controls and responsive overflow. Column visibility remains a later enhancement.
- Toasts and inline feedback for successful, failed and pending operations.
- Skeletons, empty states and recoverable error panels.

Acceptance: each control has a real action, keyboard interaction, validation and loading/error states. Avoid decorative controls that imply unavailable functionality.

## Phase 3 — research workflow completion

Finish one user journey at a time:

1. Dataset workspace: inspect provenance, validation issues, corporate-action readiness and usage-rights state.
2. Experiment workspace: prepare a typed configuration, validate inputs, run an available local workflow, and inspect a saved run.
3. Result details: show equity and benchmark series only when real data exists; add drawdown, fees, slippage, walk-forward fold diagnostics and accessible table alternatives.
4. Paper portfolio: show multi-instrument positions, quote-currency balances, reservations, fills, rejection reasons and audit verification.
5. Governance and audit: make evidence scope, expiry, unresolved items and local-vs-central audit boundaries explicit.

Acceptance: every displayed result identifies its source dataset, configuration, timestamp, unit and relevant limitations. No fabricated prices, profits or connected states.

## Phase 4 — responsive quality and release readiness

- The mobile navigation drawer supports Escape dismissal, keyboard focus containment, focus return, background scroll locking and an inert page backdrop while open.
- A keyboard-visible skip-to-content link is available on every dashboard route.
- The sidebar returns to its normal desktop navigation mode when the viewport grows past the mobile breakpoint.
- Test desktop, tablet and mobile widths; do not simply shrink dense tables.
- Add keyboard-only and screen-reader checks for navigation, menus, forms and tables.
- Verify contrast and status communication without colour alone.
- Playwright browser tests cover the mobile navigation drawer, keyboard focus containment, Escape dismissal, focus restoration, route navigation, skip-to-content behaviour and the production paper-workspace boundary.
- Extend browser coverage across dataset inspection, experiment history, paper portfolio, theme switching and narrow-screen overflow checks.
- Run Web CI in `atlas-quant-web`: TypeScript, ESLint, a production Next.js build and Playwright browser tests.
- Review third-party notices, accessible labels, dependency licences and bundle size.

Acceptance: the frontend is a polished local research application with complete, truthful UI states and repeatable CI.

## Phase 5 — frontend integration contract

Before creating the separate API backend, document the frontend's needs as typed contracts:

- Dataset inventory and dataset detail.
- Experiment creation, job status and run results.
- Paper account snapshots, orders, fills and gate decisions.
- Instrument review records and audit events.
- Workspace identity and authorization roles.

Keep data schemas versioned and keep all financial calculations and policy decisions in the Python core. The future API should call the Python package rather than reimplementing its calculations in TypeScript.

## What remains outside this frontend phase

Neon Managed Better Auth UI and backend token verification have been implemented across the separate web and API repositories. Shared dataset/experiment storage, background research workers, remote multi-user access and any live exchange/broker integration remain separate backend milestones. Do not expose the current localhost-only file APIs as a public service. Live execution remains a separately reviewed future capability, not a frontend feature.
