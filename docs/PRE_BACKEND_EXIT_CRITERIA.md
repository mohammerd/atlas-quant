# Pre-backend exit criteria: data, accounting and V1 evidence

**Status:** planning decision for the next engineering milestone  
**Reviewed:** 15 December 2026  
**Baseline:** \`main\` at \`aa708c0253becba3ce46d68d19388684286f85a6\`

## Decision

Do not begin the multi-user backend yet. Finish the local-first market-data and corporate-action contracts first. Atlas currently has raw daily equity ingestion, research/backtesting, a historical single-instrument paper simulator and a read-only forward shadow observer. It does not yet have a qualified corporate-action-aware equity dataset, a licensed production data arrangement, or a completed real-data forward paper-ledger record.

The next milestone is therefore **equity data qualification and corporate-action accounting**. It is a dependency of trustworthy research results, paper-ledger reconciliation and any backend schema.

## What exists today

- Canonical Decimal OHLCV bars and CSV/Parquet import, validation and provenance checks.
- Read-only public data adapters for Alpha Vantage, Binance spot and optional CCXT spot.
- An Alpha Vantage daily equity adapter, but its OHLCV is explicitly marked \`unadjusted\`.
- A dataset manifest and a research-promotion evidence gate with separate manifest, data-rights and corporate-action review booleans.
- A historical one-instrument paper runner, SQLite ledger, Shariah/risk pre-trade gates and audit-chain verification.
- A foreground Alpha Vantage daily-equity observer that records a baseline, provisional/confirmed bars and shadow strategy weights. It does not touch the paper ledger or evaluate the Shariah/risk gates.

The code does not currently model split, cash-dividend, bonus-issue or rights-issue events as first-class accounting inputs. A free-text adjustment label is not sufficient to establish that returns and account balances are correct.

## Provider research and selection

Provider coverage and price pages were checked on 15 December 2026. Prices are indicative published list prices; confirm the latest quote, applicable tax, market coverage, and permitted use directly with the provider before subscribing.

### Candidate A — Nigerian Exchange (NGX) official API

The NGX developer portal currently lists these annual products:

| Product | Published local price | What it provides |
|---|---:|---|
| End-of-day prices | ₦125,000 | Daily market prices for listed securities |
| Interday prices | ₦300,000 | OHLCV history up to 10 years for specified securities |
| Historical dividends — selected security | ₦250,000 | Historical dividends for one or more selected securities |
| Historical dividends — all securities | ₦600,000 | Historical dividends across listed firms |
| NGX news and corporate actions | ₦650,000 | News and corporate-action information |

Sources:
- NGX API products and prices: https://marketdataapiv3.ngxgroup.com/portal/getstarted/index
- NGX data access and market-data agreement information: https://ngxgroup.com/exchange/data/
- NGX data pricing, policies and contracts: https://ngxgroup.com/exchange/data/data-pricing-policies-contracts/
- NGX authorized data vendors: https://ngxgroup.com/exchange/data/vendors-list/

**Assessment:** this is the first provider to evaluate if Nigeria is the first target market. Ask NGX to confirm the precise instrument universe, historical coverage, data fields, adjustment factors, dividend and split/bonus/rights event completeness, corrections policy, authentication and quotas, and rights for local storage, internal research, charting, derivative calculations and external display. Do not assume that buying an API product grants every redistribution or derived-data right. NGX's published policy states that usage and dissemination are governed by its market-data agreements; confirm the current agreement and required permission for Atlas's exact use case.

The lowest published price is not necessarily the correct product. The EOD price product may be sufficient for a display proof of concept but is not the same as the 10-year interday history or the separate corporate-action/dividend products needed for historical research accounting.

### Candidate B — EOD Historical Data (EODHD)

EODHD lists the Nigerian Stock Exchange using the \`XNSA\` exchange code. Its published personal EOD All-World plan is $19.99 monthly or $199 annually; the free tier lists 20 calls per day and one year of EOD, splits and dividends. These are personal-use plans.

Its corporate pricing page lists an internal-use commercial plan at $499 monthly ($4,990 annually) and an enterprise plan at $2,499 monthly ($24,990 annually). The internal-use plan explicitly does not permit sharing data outside the company. A data services agreement is shown as included with the enterprise plan. Atlas must obtain written confirmation of the exact permitted rights before using EODHD data in a product or sharing it with external users.

Sources:
- NGX/XNSA coverage: https://eodhd.com/list-of-stock-markets
- Personal pricing: https://eodhd.com/pricing/
- Personal plan scope: https://eodhd.com/help/plans
- Commercial/B2B pricing and use limits: https://eodhd.com/commercial-pricing
- Data adjustment methodology: https://eodhd.com/help/methodology

EODHD documents that raw OHLC remains unadjusted, adjusted close includes splits and dividends, and volume is adjusted for splits. It also documents split-adjusted OHLC through its Technical API and a method for deriving fully adjusted OHLC. Its historical adjusted-close series may be recalculated when later corporate actions are added. Therefore the adapter must preserve raw values, the adjustment methodology, the retrieval timestamp and the exact data snapshot; it must not silently replace raw execution prices with dividend-adjusted history.

**Assessment:** useful for a personal technical evaluation and possibly an internal dataset pilot, but not approved as Atlas's product data source until the commercial/display/redistribution rights and NGX data lineage are confirmed in writing.

### Candidate C — Financial Modeling Prep (FMP)

FMP's published Ultimate tier lists global coverage and 30+ years of history at $99 per month when billed annually. FMP's FAQ distinguishes close adjusted for splits from adjusted close adjusted for splits and dividends. Its pricing page says displaying or redistributing FMP data requires a specific Data Display and Licensing Agreement.

Sources:
- Pricing and coverage: https://site.financialmodelingprep.com/pricing-plans
- Adjusted price FAQ: https://site.financialmodelingprep.com/faqs

**Assessment:** keep as a comparison candidate. Confirm NGX ticker coverage, required tier and written licence before investing in an adapter. A global plan label alone is not evidence that a particular exchange or instrument is covered.

## Required data contract before an adapter is promoted

Atlas must preserve the difference between market observations and corporate-action accounting:

1. **Raw market bars:** provider-native open, high, low, close and volume, including source, exchange, instrument identifier, trading currency, timezone/calendar, frequency, retrieval time and raw snapshot checksum.
2. **Split/bonus events:** event identifier, instrument, announcement/ex-date/effective date where supplied, ratio (new shares per old share), source and provider revision/version. Application to the paper ledger must adjust units and per-share cost basis without creating cash profit or loss.
3. **Cash dividends:** event identifier, instrument, ex-date, payment date, gross amount per share, currency, withholding/tax fields if provided, source and revision. For a paper position, dividend entitlement and cash credit must follow the chosen accounting convention and event dates; it must not be double-counted in a dividend-adjusted price series.
4. **Other actions:** rights issues, spin-offs, mergers, delistings and symbol changes must either have explicit supported accounting behaviour or fail closed with a visible unsupported-action blocker. Do not silently discard them.
5. **Adjustment views:** raw prices, split-adjusted series and total-return/dividend-adjusted series must be distinguishable. Total-return adjusted bars are useful for some research comparisons but are not historical executable fill prices. The selected series and adjustment methodology must be explicit in every run.
6. **Revisions:** provider corrections or revised adjustment factors create a new immutable dataset snapshot with a new checksum and retrieval timestamp. Existing research runs keep their original dataset identity.

The first implementation should support split and cash-dividend events end-to-end. Unsupported events must block research promotion and paper-ledger sign-off until implemented and independently tested.

## Work to finish before backend

### Milestone 1 — choose the first market and obtain data rights

- Select the first equity universe: NGX or another explicitly named exchange.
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

- Add a dataset readiness report with separate blockers for provenance, provider entitlement, corporate-action coverage, adjustment mode, calendar/gaps, symbol identity and unsupported events.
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
