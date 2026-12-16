# FX settlement and multi-currency ledger design

**Status:** Multi-currency portfolio accounting implemented; FX settlement and posting not implemented  
**Current runtime state:** FX transaction simulation remains disabled (allow_fx=False).

## 1. Purpose

Define the minimum safe architecture for recording a genuine spot currency exchange in a local paper ledger. The goal is to represent both currency legs and settlement evidence accurately—not to infer a completed exchange from a reference-rate feed or a strategy's price movement.

This document does not enable FX, connect to a broker or bank, approve a venue, or authorize live transactions.

## 2. Current system gap

The current implementation has four material limitations:

1. The Alpha Vantage FX adapter returns reference rates. It does not show that the sold currency was debited or the purchased currency was credited.
2. The paper ledger can maintain separate cash balances by quote currency, but it does not settle a genuine exchange or maintain pending incoming/outgoing transfer balances.
3. The existing FX review and settlement inputs are caller-supplied booleans. They are not authenticated settlement records.
4. There is no production evidence source proving that the purchased currency is final, credited, and available to use.

For these reasons, allow_fx=False must remain the default and no FX paper transaction should be accepted by the current engine.

## 3. Scope and non-goals

The first implementation remains local and paper-only. It may validate sanitised, manually supplied evidence fixtures for deterministic tests, but it must not call private bank or broker endpoints.

Out of scope:

- Live order routing, broker credentials, custody, deposits, withdrawals, or fund movement.
- Margin, borrowing, leverage, negative balances, or short currency positions.
- Swaps, rollover charges, forwards, futures, options, CFDs, perpetuals, spread bets, or price-only cash settlement.
- Automatic approval of a venue, currency pair, broker contract, or strategy.
- Treating an indicative market-data rate as an executed exchange rate.

## 4. Proposed domain contracts

The initial immutable contracts now live in `src/atlas_quant/paper/settlement.py` and are re-exported from `atlas_quant.paper`.

### Currency amount

A `CurrencyAmount` contains a three-letter uppercase currency code and a positive `Decimal` amount. The current contract validates code shape only; it does not query an up-to-date ISO currency registry or enforce currency-specific minor-unit precision. Binary floating-point values are rejected.

### Exchange proposal

An `FXExchangeProposal` binds one exact research proposal to:

- A stable proposal identifier and idempotency key.
- Exact sell and buy currency codes and amounts.
- A positive quote rate expressed as units of buy currency per one unit of sell currency.
- Venue and contract identifiers.
- Quote creation and expiry timestamps, both timezone-aware.
- A reference to the exact external review record.
- An optional fee amount denominated in its actual currency.

The contract does not infer that a quote is an executed exchange or settle currency balances.

### Settlement evidence

An `FXSettlementEvidence` binds to one proposal and contains two separate `SettlementLegEvidence` records:

- A debit of the exact sold currency amount.
- A credit of the exact purchased currency amount.
- Transaction references and timezone-aware event timestamps for each leg.
- Finality timestamps for final legs and an availability timestamp for the purchased-currency credit.
- A SHA-256 checksum for the sanitised evidence package.
- An evidence class identifying a test fixture, manual unverified record, or external-attestation claim.

The evidence class and reviewer reference are supplied values. This module cannot authenticate a provider, reviewer, bank statement, or transaction reference. A clean structural validation is not settlement approval and cannot post to the paper ledger.

### Structural validation

`validate_against` checks the proposal ID, currency and amount equality, quote window at the debit event, debit/credit ordering, leg finality, reversal state, finality time, and acquired-currency availability as of the selected check time. It returns machine-readable issue codes.

A mechanically consistent result is not an independently authenticated settlement. `SettlementValidation.external_authentication_established` and `ledger_posting_enabled` remain false by design in this milestone.

### Multi-currency balance

The ledger now maintains settled and reserved cash separately for each account/currency pair. Available cash is derived as settled less reserved. The multi-market paper runner preserves each quote currency and requires explicit valuation rates for non-base currency balances and positions. It does not yet track pending incoming/outgoing settlement amounts, currency precision registries, or a posted two-currency exchange.

The ledger must not convert every balance into one base currency and treat the conversion as if the second currency were actually received. Any base-currency valuation is a reporting view only.

## 5. Transaction lifecycle

Use an explicit state machine:

`proposed → quoted → awaiting_settlement → settled`

Terminal alternatives are `rejected`, `expired`, and `cancelled`. A transition to `settled` is allowed only after both debit and credit legs have matching evidence and the acquired balance is final and available.

The final ledger event should apply both currency legs atomically:

1. Verify that the source currency has enough settled, unreserved cash.
2. Debit the exact sold amount.
3. Credit the exact purchased amount.
4. Record fees in their actual currency.
5. Link all entries to one exchange event and one proposal ID.
6. Persist the event idempotently so replaying the same evidence cannot apply it twice.

If either leg is absent, mismatched, pending, reversed, or not available, the exchange remains unsettled and no purchased-currency balance is credited as available.

## 6. Invariants

The implementation and tests must prove:

- Every exchange contains exactly one sold leg and one purchased leg.
- Currency codes, amounts, instrument pair, venue, and proposal ID match the supplied evidence.
- The two legs are recorded as one atomic event; partial posting is impossible.
- Settled balances cannot become negative.
- No exchange may use a quote before its creation or at/after its expiry.
- A pending or provisional credit is not spendable.
- Both legs are final and the purchased balance is available before the event is considered mechanically complete.
- Evidence cannot be replayed against another proposal or consumed twice.
- Reversals and corrections are append-only compensating events, never edits to historical ledger entries.
- Every rejected proposal retains specific, machine-readable reasons.

## 7. Verification and activation gates

Before any FX paper capability is considered, the project must have:

1. A reviewed venue and contract specification for the exact currency pair and transaction flow.
2. An independently verified source format for both currency legs and settlement finality.
3. A multi-currency ledger with deterministic, atomic debit/credit accounting.
4. Tests for precision, partial settlement, delayed credit, reversals, duplicates, expiry, mismatch, and restart/replay.
5. A complete audit record that links proposal, review, evidence, and ledger event.
6. Independent technical, legal, and product review of the exact venue and contract.

Passing software tests alone is not enough to activate FX. Keep `allow_fx=False` until all gates are independently satisfied and a separate implementation decision is approved.

## 8. Suggested implementation sequence

- **Phase A — contracts (implemented):** add typed currency amounts, exchange proposals, evidence states, and structural validation fixtures.
- **Phase B — portfolio accounting (implemented):** use per-currency cash balances in one multi-market account, reserve buy funds, and include multiple instrument series in shared portfolio snapshots and risk evaluation.
- **Phase C — settlement lifecycle (not implemented):** add pending incoming/outgoing buckets, a verified evidence source, finality and availability checks, and atomic two-leg journal posting.
- **Phase D — replay (partial):** deterministic multi-market historical paper replay and local audit verification are implemented; settlement-specific replay and reversals remain future work.
- **Phase E — review:** independently inspect the exact contract and evidence source before considering a separate activation proposal.

Do not implement FX routing or turn on `allow_fx` as part of the domain-model milestone.
