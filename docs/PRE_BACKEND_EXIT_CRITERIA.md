# Pre-backend exit criteria: data, accounting and V1 evidence

**Status:** US equities selected; provider qualification and corporate-action accounting remain open  
**Reviewed:** 15 December 2026  
**Baseline before this PR:** `main` at `9ffd55d48efa442acf30d46a16da0b59a834e82e`

## Decision

Do not begin the multi-user backend yet. US-listed common stocks on Nasdaq and NYSE are now the first market, with daily USD data as the V1 target. Finish the local-first market-data, reference-data, calendar, rights and corporate-action gates first. Atlas has research/backtesting, a historical single-instrument paper simulator and a read-only forward shadow observer, but it does not yet have a provider-approved, corporate-action-qualified US equity dataset or a completed real-data forward paper-ledger record.

The next milestone is therefore **equity data qualification and corporate-action accounting**. It is a dependency of trustworthy research results, paper-ledger reconciliation and any backend schema.

## What exists today

- Canonical Decimal OHLCV bars and CSV/Parquet import, validation and provenance checks.
- Read-only public data adapters for Alpha Vantage, Binance spot and optional CCXT spot.
- An Alpha Vantage daily equity adapter, but its OHLCV is explicitly marked `unadjusted` and does not yet map to the canonical US exchange-qualified instrument identity.
- Typed, versioned stock-split, cash-dividend and unsupported-action records with snapshot hashing and fail-closed event validation (`src/atlas_quant/data/corporate_actions.py`).
- An initial US daily-equity readiness evaluator covering raw USD bars, common-stock reference identity, manifest checksum binding, explicit internal-use rights, exchange-session coverage and corporate-action history (`src/atlas_quant/data/readiness.py`). It is not yet wired into the CLI or research-promotion gate; external evidence remains manually supplied and unauthenticated by the evaluator.
- A dataset manifest and a research-promotion evidence gate with separate manifest, data-rights and corporate-action review booleans.
- A historical one-instrument paper runner, SQLite ledger, Shariah/risk pre-trade gates and audit-chain verification.
- A foreground Alpha Vantage daily-equity observer that records a baseline, provisional/confirmed bars and shadow strategy weights. It does not touch the paper ledger or evaluate the Shariah/risk gates.

Corporate actions are now typed as data inputs, but they are not yet applied to paper positions or the ledger. The accounting layer still needs split unit/cost-basis handling, dividend entitlement and cash-credit handling, idempotency, revision conflict handling and reconciliation tests. Bonus/rights issues and other unsupported actions continue to block readiness.

## Provider research and selection

US equities were selected as the first market on 15 December 2026. The first data scope is daily USD common stocks primarily listed on Nasdaq and NYSE.

The current provider shortlist and provider-specific coverage, pricing and licensing questions are maintained in [US equities V1 scope and provider evaluation](US_EQUITIES_V1_SCOPE.md). Tiingo is the first candidate to request a written startup quote and matched raw-bars/corporate-actions sample from; Massive is the commercial comparison candidate; the existing Alpha Vantage adapter remains a technical/internal adapter only. **No provider is approved or selected yet.**

Do not buy a subscription or build a production adapter until the provider confirms in writing the rights for private storage, internal research, derived analytics, dashboard display and any future customer access. A low-cost personal plan must not be assumed to cover business or redistribution use. Keep raw samples and API credentials out of Git.

## Required data contract before an adapter is promoted

Atlas must preserve the difference between market observations and corporate-action accounting:

1. **Raw market bars:** provider-native open, high, low, close and volume, including source, exchange, instrument identifier, trading currency, timezone/calendar, frequency, retrieval time and raw snapshot checksum.
2. **Split/bonus events:** event identifier, instrument, announcement/ex-date/effective date where supplied, ratio (new shares per old share), source and provider revision/version. Application to the paper ledger must adjust units and per-share cost basis without creating cash profit or loss.
3. **Cash dividends:** event identifier, instrument, ex-date, payment date, gross amount per share, currency, withholding/tax fields if provided, source and revision. For a paper position, dividend entitlement and cash credit must follow the chosen accounting convention and event dates; it must not be double-counted in a dividend-adjusted price series.
4. **Other actions:** rights issues, spin-offs, mergers, delistings and symbol changes must either have explicit supported accounting behaviour or fail closed with a visible unsupported-action blocker. Do not silently discard them.
5. **Adjustment views:** raw prices, split-adjusted series and total-return/dividend-adjusted series must be distinguishable. Total-return adjusted bars are useful for some research comparisons but are not historical executable fill prices. The selected series and adjustment methodology must be explicit in every run.
6. **Revisions:** provider corrections or revised adjustment factors create a new immutable dataset snapshot with a new checksum and retrieval timestamp. Existing research runs keep their original dataset identity.

Typed split and cash-dividend event contracts are implemented. End-to-end accounting remains incomplete: splits and dividends must be applied exactly once and reconciled through cash, units, cost basis, equity and immutable audit events. Unsupported events must block research promotion and paper-ledger sign-off until implemented and independently tested.

## Work to finish before backend

### Milestone 1 — choose the first market and obtain data rights

- US-listed common stocks on Nasdaq and NYSE are selected as the first equity universe. The market selection is closed; the data-provider selection remains open.
- Request a representative sample from the provider, including raw daily OHLCV and the related split/dividend/corporate-action history for the same instruments and dates.
- Obtain written terms for internal storage, research, derived analytics, dashboard display, customer access, retention and redistribution. Record which uses are permitted and which are prohibited.
- Confirm the exact symbols, exchange codes, quote currencies, trading timezone/calendar, history depth, missing-day conventions and provider correction policy.
- Do not put an API key, paid dataset or licensed raw sample in Git.

**Exit evidence:** a documented provider decision, usage-rights record and one real sample whose origin and retrieval details can be verified.

### Milestone 2 — model and test corporate-action accounting

- Add typed, versioned event contracts for splits and cash dividends.
- Add an adapter boundary that returns raw bars and corporate-action events independently.
- Add deterministic split application to paper positions, unit precision and cost basis.
- Add dividend entitlement/credit handling with explicit ex-date/payment-date semantics and ledger audit events.
- Make the paper ledger idempotent against duplicate provider event IDs and fail closed on conflicting event revisions.
- Add tests proving that splits do not create artificial P&L, dividends are credited once, duplicate events are harmless, and unsupported actions block the run.
- Preserve raw bars for simulated fills; never feed dividend-adjusted OHLC into the fill price path.

**Exit evidence:** accounting reconciliation tests pass from raw bars plus corporate actions to cash, quantity, cost basis, equity and immutable audit events.

### Milestone 3 — data readiness and promotion

- An initial US-specific readiness evaluator is implemented. It blocks missing or mismatched provenance, checksum verification, provider rights, common-stock identity, exchange calendar/session coverage, raw adjustment mode and corporate-action evidence. See [US equity dataset readiness](US_EQUITY_DATA_READINESS.md).
- Still required: generate calendar evidence from a versioned and independently reviewed Nasdaq/NYSE schedule; connect a point-in-time reference master with listing-history coverage; load real provider data and action snapshots; and integrate the report into the CLI and research-promotion gate.
- Keep legal/data-rights review and qualified Shariah review as distinct human-evidence requirements. An adapter or schema validator cannot authenticate either one.
- Make research promotion consume validated dataset-readiness evidence rather than accepting an unrelated boolean claim that corporate actions were reviewed.
- Ensure an unadjusted equity dataset cannot be labelled corporate-action-ready for long-horizon return research.
- Retain the current default-deny Shariah rules for missing, expired, disputed, conditional or mismatched instrument reviews.

**Exit evidence:** tests demonstrate that a raw/unadjusted or unlicensed dataset cannot pass the relevant promotion gate by changing a display label.

### Milestone 4 — real-data operational validation

- Run the new forward observer against the selected, entitled equity source. Preserve the provider snapshots and verify the JSONL hash chain.
- Require actual new provider bars, not just repeated baseline snapshots.
- Reconcile the event feed against the provider's historical corrections and corporate-action records.
- Obtain genuine, current, exact-instrument qualified-adviser review evidence before any gated paper proposal can pass.
- Run a fresh, isolated paper account using raw bars plus supported corporate-action events and both existing pre-trade gates. Reconcile ledger cash, units, dividends, fees, fills and audit chain.
- Retain provider, review and run evidence privately and never commit secrets or unlicensed data.

**Exit evidence:** an independently repeatable data → validation → research → forward observation → Shariah/risk-gated paper ledger trace using real inputs. This still does not authorize live execution.

## Backend start gate

Start backend architecture only after Milestones 1–3 are complete and Milestone 4 has enough real evidence to freeze the domain contracts. The backend should not be used to hide unresolved market-data or accounting semantics.

When those gates pass, the proposed minimal backend is:

- **FastAPI** as the API boundary, keeping the Python research and accounting package as the engine.
- **PostgreSQL** for users, permissions, instrument metadata, dataset versions, experiment metadata, review references, paper-account state and audit event metadata.
- **SQLAlchemy 2.x + Alembic** for typed persistence and reviewed schema migrations.
- **Pydantic** for request/response contracts and strict validation.
- **Private object storage** for licensed Parquet snapshots and run artefacts; large market files should not be stored as database rows.
- **Next.js dashboard** as the API client. It must not make governance, risk or ledger decisions in the browser.
- A narrow role model (owner/admin, researcher, reviewer, read-only viewer) with two-person or independent review for high-impact governance changes.
- Append-only, access-controlled audit events; backup/restore tests; secret management; retention and data-entitlement enforcement.

Do not add Redis, message queues, microservices or broker connectors until measured requirements justify them. V1 backend remains research and paper-only. No live-order, custody, funding or exchange-private endpoints are in this scope.

## First engineering sequence

1. Provider and licensing decision.
2. Corporate-action domain contracts and split/dividend ledger accounting.
3. Dataset readiness gate and provider adapter.
4. Real-data forward observation and paper-ledger reconciliation.
5. V1 sign-off review.
6. Backend domain/API design and implementation.

This sequence prevents us from persisting the wrong price semantics or embedding unlicensed data in a multi-user product.
