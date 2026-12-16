# FX settlement and multi-currency ledger design

**Status:** Portfolio accounting across quote currencies is implemented; FX settlement and posting are not implemented  
**Current runtime state:** FX transaction simulation remains disabled (`allow_fx=False`).

## 1. Purpose

Define the minimum safe architecture for representing a spot currency exchange in a local paper ledger. The objective is to distinguish ordinary portfolio valuation from a genuine exchange in which one currency is debited and another is credited, final and available.

This document does not enable FX, connect to a broker or bank, approve a venue, or authorize live transactions.

## 2. Current implementation

Atlas now supports separate cash balances and long positions in multiple quote currencies within one paper account. The multi-market Python runner can process more than one instrument in that account and produce a base-currency snapshot using explicit caller-supplied valuation rates.

The ledger also supports order-level buy-cash reservations. A buy reservation reduces available quote cash, is consumed or released inside the paper ledger workflow, and is reflected in the account hash-chained audit log.

These capabilities solve portfolio accounting and overspending problems. They do not settle currency transfers or exchanges.

## 3. Remaining system gap

1. The Alpha Vantage FX adapter returns reference rates. It does not show that sold currency was debited or purchased currency was credited.
2. The paper ledger has no pending-incoming or pending-outgoing settlement buckets.
3. The ledger has no atomic, two-currency settlement journal that posts the source debit and destination credit as one authenticated event.
4. The existing FX review and settlement inputs are caller-supplied values, not authenticated evidence.
5. There is no production evidence source proving that purchased currency is final and available to use.

For these reasons, `allow_fx=False` must remain the default. The multi-market paper runner explicitly rejects FX instruments.

## 4. Implemented portfolio accounting

The existing `PaperLedger` stores settled and reserved cash independently by currency. Portfolio snapshots preserve each cash balance and position in its own denomination. A caller must supply an explicit positive valuation rate for each non-base currency; rates are used only for reporting and risk calculations.

Buy orders can reserve quote cash only after an allowed pre-trade decision is stored. The reservation is keyed by order ID, reduces available cash, and is consumed/released transactionally with the paper fill. Cancellation releases any remaining reservation. Reservation lifecycle records join the per-account audit hash chain.

The multi-market Python API uses this shared ledger for multiple instrument series and strategies. Its current supported policy paths are equities with required evidence and cash-funded crypto spot. FX instruments remain blocked.

## 5. Not implemented: settlement buckets and posting

A future ledger version may add, per account and currency:

- Settled and available balance.
- Reserved amount for accepted orders.
- Pending incoming amount, unavailable until settlement is final.
- Pending outgoing amount, unavailable for new orders once committed.
- Versioned currency precision and an explicit settlement transaction identifier.

A future exchange should create one immutable transaction with at least two linked ledger legs:

- Debit of the exact sold currency.
- Credit of the exact purchased currency.

The debit and credit must be committed atomically. If either leg is missing, mismatched, pending, reversed or unauthenticated, neither leg may be posted as a completed exchange. Corrections and reversals must be compensating events, not edits to history.

## 6. Existing evidence contracts

The immutable contracts in `src/atlas_quant/paper/settlement.py` represent:

- A stable proposal and idempotency key.
- Exact sell and buy currency/amounts.
- Quote rate, venue, contract and review references.
- Separate debit and credit evidence legs.
- Finality and credit-availability timestamps.
- Sanitised evidence checksum and evidence class.

Structural validation checks identity, amount, currency, timestamps, quote validity and leg ordering. A mechanically consistent result does not authenticate a provider, reviewer, bank statement or transaction reference. It cannot post to the portfolio ledger.

## 7. Activation gates

Before any FX paper capability is considered:

1. Review the exact venue, instrument pair and contract terms independently.
2. Define and test an authenticated evidence-source format for both settlement legs.
3. Implement currency precision and the pending/settled accounting lifecycle.
4. Implement atomic two-leg journal posting with idempotency and compensating reversals.
5. Test delayed credits, partial settlement, duplicate evidence, expiry, mismatches, reversals and restart/replay.
6. Complete independent technical, legal and product review of the exact transaction flow.

Passing software tests alone is not enough to activate FX. Keep `allow_fx=False` until all gates are independently satisfied and a separate activation decision is made.

## 8. Delivery sequence

- **Phase A — evidence contracts (implemented):** typed currency amounts, exchange proposals, settlement evidence and structural validation.
- **Phase B — portfolio accounting (implemented):** per-currency cash balances, order-level buy reservations, multi-market portfolio snapshots and shared risk evaluation.
- **Phase C — settlement lifecycle (not implemented):** pending incoming/outgoing balances, authenticated evidence source, finality checks and two-leg journal posting.
- **Phase D — replay and recovery (partial):** deterministic multi-market historical paper replay and local audit verification exist; settlement-specific replay/reversal testing remains future work.
- **Phase E — review and activation (not started):** independent review of the exact venue, evidence source and contract before any separate FX activation proposal.

Do not implement FX routing or turn on `allow_fx` as part of the portfolio-accounting milestone.
