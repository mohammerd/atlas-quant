# Atlas paper ledger

## Scope

The V1 paper ledger is a local SQLite component. It applies simulated fills, maintains cash balances by quote currency and long positions, records order state and exposes portfolio snapshots. A multi-market Python runner can share one account across multiple instrument series. The ledger has no broker credentials, exchange-private API access or real order routing.

## Accounting rules

- All stored quantities and monetary amounts, including aggregate position cost basis, are serialized as decimal strings; Python calculations use `Decimal`. Total cost basis is stored separately from per-share average entry price so split ratios with repeating decimal prices do not rewrite the aggregate basis.
- A buy debits quote-currency cash by `quantity × execution price + fee`.
- Buy-side fees are included in the stored aggregate cost basis and reflected in average entry price.
- A sell requires an existing long position and cannot exceed its quantity. It credits quote-currency cash by `quantity × execution price − fee`.
- Realised P&L on a sell is net sale proceeds less the portion of stored aggregate cost basis allocated to the units sold.
- Partial fills update the weighted average execution price; the order cannot be overfilled.
- A fill ID is idempotent. Replaying an identical fill returns without changing balances; reusing the ID with different content is an integrity error.
- Cash reserved for other orders is excluded from available cash when processing buys. V1 does not yet reserve cash automatically when an order is accepted.
- Position marks update valuation only; they do not create fills or change cash.

## Buy-order cash reservations

A buy order may reserve settled quote cash only after its allowed pre-trade decision has been persisted. The reservation is keyed by account and order ID and increases the currency balance's reserved amount without changing settled cash.

- Available cash is settled cash less all active reservations in that currency.
- In the multi-market historical runner, the reservation is calculated from the next bar's high plus the configured fee/slippage allowance. That high is used only as a conservative reservation bound; strategy signals still use the available historical prefix and simulated fills still occur at next-bar close. This technique is for historical replay only, not a live-order estimate.
- A fill consumes its reservation inside the same SQLite transaction as the cash, position, fill and order updates. If the fill cost exceeds the remaining reservation, the complete transaction fails and is rolled back.
- Unused reserved cash is released when an order is fully filled. Cancelling an order releases its remaining reservation.
- Repeating an identical active reservation request is idempotent; conflicting data for the same order is an integrity error.
- Reservation, consumption and release events are appended to the account's hash-chained audit history.

Reservations prevent accepted paper buy orders from independently claiming the same settled cash. They are not bank holds, exchange locks or proof of external funds. The existing single-instrument runner may continue to apply fills without a reservation for backwards compatibility; the multi-market runner always reserves accepted buys.

## Corporate-action accounting

The ledger supports the typed `StockSplit` and `CashDividend` events from
`atlas_quant.data.corporate_actions`. It does not silently apply unknown event
types: rights issues, spin-offs, mergers, symbol changes, delistings and other
unsupported actions fail closed.

- Apply each event to the account on its UTC ex-date, before recording any fill
  or mark for that instrument on that date. Source and event ID form an immutable
  idempotency key. Replaying identical event data is a no-op; a changed payload
  or provider revision under the same key is an integrity error and requires a
  clean replay.
- A stock split multiplies units by the stated new-shares-per-old-share ratio
  and divides the average entry price and last mark by that ratio. Stored total
  cost basis is preserved exactly; market value is preserved to Decimal
  arithmetic precision. No cash or P&L is created. Open orders
  for that instrument must be cancelled or resolved before the split. Fractional
  units remain decimal quantities; cash-in-lieu accounting is not implemented.
- A cash dividend accrues a gross receivable using the position quantity held
  when the ex-date action is applied. The receivable is included in portfolio
  equity and realized P&L, but is not included in settled or available cash.
  Selling the shares after the ex-date does not remove the accrued entitlement.
- `settle_due_dividends` transfers receivables into settled cash on or after
  their payment dates. Settlement is idempotent and does not recognize income a
  second time, so moving the amount from receivable to cash does not change equity.
- Dividend currency must match the position quote currency. The V1 ledger books
  gross declared amounts; withholding taxes, fees, local tax treatment,
  purification and cash-in-lieu are outside this accounting contract.

These are ledger primitives. The US-equity `paper-simulate` CLI now requires a
passing readiness report and supplies its validated corporate-action snapshot
to the runner. The runner applies events in date order, with splits before
same-date dividends, using raw unadjusted share-volume bars. On a split date,
an outstanding unfilled next-bar order is cancelled before units are adjusted;
the strategy then sees pre-split history restated into current share units.
Dividend receivables are paid on the first replay bar on or after their payment
dates. The lower-level Python runner keeps the snapshot parameter optional for
non-CLI/test integrations; callers omitting it are responsible for their own
readiness and adjustment controls.

## Audit and persistence

- The latest order state is stored for retrieval; each transition is separately written to the audit log.
- Fill records and audit events are protected against update/delete by SQLite triggers.
- Audit events are hash-chained per account. `verify_audit_chain` detects payload, order or hash-chain modifications.
- This is an application-level local integrity mechanism, not tamper-proof storage against an attacker who can replace the database file, drop triggers or rewrite the complete chain. Production use would require protected external backups and independent audit storage.
- Each fill and its associated cash, position, order and audit changes execute in one SQLite transaction. A failure rolls back every change.

## Portfolio valuation

Cash and position amounts remain denominated in their original currencies. A base-currency snapshot requires explicit `fx_rates` for every non-base currency. Rates are supplied by the caller and are not silently fetched or inferred. The snapshot includes settled cash, marked position value, realised P&L and unrealised P&L. It is a paper valuation, not an executable quote.

## Example

```python
from datetime import UTC, datetime
from decimal import Decimal

from atlas_quant.paper.ledger import PaperLedger

ledger = PaperLedger(".atlas/paper-ledger.sqlite3")
ledger.create_account(
    "demo-paper",
    base_currency="USD",
    opening_cash={"USD": Decimal("10000")},
    created_at=datetime.now(UTC),
)
```

The order must first be recorded in `pending_review` and then moved to `accepted` after independent governance and risk decisions. Only then can `apply_fill` process a simulated fill.

See `docs/PAPER_TRADING_CONTRACTS.md` for the domain types and `docs/ROADMAP.md` for the V1 delivery plan.
