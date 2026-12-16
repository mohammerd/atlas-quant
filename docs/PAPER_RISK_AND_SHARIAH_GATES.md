# Atlas independent risk and Shariah pre-trade gates

## Scope

This milestone evaluates paper-order proposals. It does not place orders, call broker endpoints, access exchange-private APIs, or make religious rulings.

The two decisions are independent:

1. The existing Shariah policy evaluates the exact instrument and transaction proposal against a current, complete, adviser-provided review record.
2. The paper risk engine evaluates account size, available cash, market-data quality, position concentration, gross exposure, loss limits, drawdown, order frequency and cooldown.

A proposal is eligible for paper acceptance only when **both** decisions pass.

## Risk defaults

The first V1 defaults are deliberately conservative and configurable:

| Control | Default |
|---|---:|
| Maximum order notional | 1,000 base-currency units |
| Maximum single-instrument allocation | 20% of portfolio equity |
| Maximum asset-class allocation | 100% of portfolio equity |
| Maximum gross exposure | 100% of portfolio equity |
| Maximum daily loss | 2% of session-start equity |
| Maximum drawdown | 10% from supplied peak equity |
| Estimated fee for pre-trade cash check | 10 basis points |
| Maximum market-data age | 48 hours |
| Maximum orders in a rolling hour | 8 |
| Minimum cooldown | 30 seconds |

These values are software defaults for testing and paper observation, not investment guidance or empirically validated portfolio limits. A release must record the actual risk configuration used by each decision. The caller supplies the session-start equity, peak equity, recent order times, and current portfolio snapshot; this first implementation does not persist or independently infer those values as a portfolio-control service.

## Data quality

The risk engine requires an explicit market-data status and timestamp. Missing, stale, duplicate, out-of-order and invalid data fail closed. Valid data still fails if its timestamp is missing, in the future, or older than the configured freshness limit.

A non-base-currency order or position requires an explicit FX conversion rate. The engine does not fetch or invent an FX rate.

## Cash and exposure

- Buy-side available cash is settled quote cash less reserved funds.
- The pre-trade cash check includes the configured fee estimate.
- Sell quantity cannot exceed the long position currently recorded in the portfolio snapshot.
- Instrument allocation and gross exposure are calculated in base currency.
- The risk engine evaluates only a proposed intent and returns an immutable `RiskDecision`; it cannot create an order or fill.

## Shariah gate

The existing policy is retained without loosening its default-deny rules:

- Exact instrument identifier and `spot` scope must match the review.
- Review status must be `approved`.
- Reviewer, methodology and decision reference must be present.
- Review dates must be timezone-aware, not future-dated, and not expired at evaluation time.
- Disabled asset classes, prohibited structures, leverage/borrowing, short selling, interest/swap charges and unmet ownership/possession conditions remain blocked.
- FX remains disabled under the default policy. Cash-funded crypto spot is enabled by default and can pass without a separate per-token review; set `require_crypto_spot_review=True` to enforce current, complete, approved review evidence for the exact instrument and `spot` scope. If a review is supplied, its scope/status/dates are still validated. Futures, forwards, options, perpetuals, CFDs, spread betting and short selling remain excluded.

A software pass records only that the configured checks passed. It is not a fatwa, investment advice, or proof that a product or venue is religiously permissible. Tests use explicitly marked fixtures and do not constitute real adviser approval.

## Ledger enforcement

The SQLite paper ledger now persists one combined pre-trade decision for each pending order. The record includes the Shariah decision, review evidence, risk decision, policy versions, applied rules, rejection codes and evaluation timestamp.

The order lifecycle is enforced at the ledger boundary:
- A new order must start as `pending_review`.
- An order cannot transition to `accepted` without a persisted decision where both gates passed.
- A blocked order cannot transition to `accepted`.
- A blocked order may transition to `rejected` only with the exact recorded rejection code.
- An approved decision cannot be used to create a rejected order.
- Pre-trade decisions are append-only and unique per order.
- Acceptance/rejection timestamps cannot precede the gate evaluation timestamp.

The strategy interface never receives the authority to set gate outcomes or mutate ledger balances.

## Known limitations before production

- This is a local paper prototype, not production compliance or risk infrastructure.
- Risk context such as peak equity, session start, recent-order history and manual-halt state must be supplied by the caller and persisted by a future orchestration layer.
- Market-data freshness and status are only as reliable as the upstream ingestion and caller.
- Explicit FX rates are inputs; their source, timestamp, validity window and provenance need to be integrated before multi-currency paper operation.
- The historical runner consumes validated stock-split and gross cash-dividend snapshots when supplied; the US-equity CLI requires the full readiness bundle. Fractional-share cash-in-lieu, withholding tax, purification, rights issues, spin-offs, mergers, symbol changes, delistings, market impact, intraday liquidity, custody and broker settlement remain unsupported.
- Risk and Shariah decisions require independent review and scenario testing before any future live-execution milestone.

See `docs/PAPER_TRADING_CONTRACTS.md`, `docs/PAPER_LEDGER.md` and `docs/ROADMAP.md`.
