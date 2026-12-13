# Atlas paper ledger

## Scope

The V1 paper ledger is a local SQLite component. It applies simulated fills, maintains cash and long positions, records order state and exposes portfolio snapshots. It has no broker credentials, exchange-private API access or real order routing.

## Accounting rules

- All stored quantities and monetary amounts are serialized as decimal strings; Python calculations use `Decimal`.
- A buy debits quote-currency cash by `quantity × execution price + fee`.
- Buy-side fees are included in average entry cost basis.
- A sell requires an existing long position and cannot exceed its quantity. It credits quote-currency cash by `quantity × execution price − fee`.
- Realised P&L on a sell is `(execution price − average entry price) × quantity − sell fee`.
- Partial fills update the weighted average execution price; the order cannot be overfilled.
- A fill ID is idempotent. Replaying an identical fill returns without changing balances; reusing the ID with different content is an integrity error.
- Cash reserved for other orders is excluded from available cash when processing buys. V1 does not yet reserve cash automatically when an order is accepted.
- Position marks update valuation only; they do not create fills or change cash.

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
