# FX settlement and multi-currency ledger design

**Status:** design proposal only  
**Current runtime state:** FX transaction simulation remains disabled (allow_fx=False).

## 1. Purpose

Define the minimum safe architecture for recording a genuine spot currency exchange in a local paper ledger. The goal is to represent both currency legs and settlement evidence accurately—not to infer a completed exchange from a reference-rate feed or a strategy's price movement.

This document does not enable FX, connect to a broker or bank, approve a venue, or authorize live transactions.

## 2. Current system gap

The current implementation has four material limitations:

1. The Alpha Vantage FX adapter returns reference rates. It does not show that the sold currency was debited or the purchased currency was credited.
2. The paper ledger is single-currency and cannot maintain independently reconciled balances for two currencies.
3. Current FX review and settlement inputs are caller-supplied booleans. They are not authenticated settlement records.
4. There is no evidence model proving that the purchased currency is final, credited, and available to use.

For these reasons, allow_fx=False must remain the default and no FX paper transaction should be accepted by the current engine.

## 3. Scope and non-goals

The first implementation should remain local and paper-only. It may validate sanitised, manually supplied evidence fixtures for deterministic tests, but it must not call private bank or broker endpoints.

Out of scope:

- Live order routing, broker credentials, custody, deposits, withdrawals, or fund movement.
- Margin, borrowing, leverage, negative balances, or short currency positions.
- Swaps, rollover charges, forwards, futures, options, CFDs, perpetuals, spread bets, or price-only cash settlement.
- Automatic approval of a venue, currency pair, broker contract, or strategy.
- Treating an indicative market-data rate as an executed exchange rate.

## 4. Proposed domain contracts

### Currency amount

A CurrencyAmount should contain an ISO 4217 currency code and a positive Decimal amount. Currency precision must be derived from a versioned currency metadata table; binary floating-point values must never be used for ledger balances.

### Exchange proposal

An FXExchangeProposal should bind one exact transaction to:

- A stable proposal identifier and idempotency key.
- Exact sell and buy currency codes and amounts.
- The agreed spot rate, quote currency, fee, and any explicitly disclosed charge.
- Venue and contract identifiers, not merely a ticker symbol.
- Quote creation and expiry timestamps, both timezone-aware.
- A reference to the exact instrument/contract review and its effective scope.

The proposal must not be accepted when the quote has expired, a leg is missing, a currency is unsupported, or the contract scope does not match.

### Settlement evidence

An FXSettlementEvidence should bind to one proposal and capture separate evidence for both legs:

- Exact amount and currency debited from the source balance.
- Exact amount and currency credited to the destination balance.
- A transaction reference for each leg, supplied by the evidence source.
- Evidence origin, event status, event timestamp, finality timestamp, and availability timestamp.
- A content checksum and review reference for the sanitised evidence package.
- A clear evidence class: test_fixture, manual_unverified, or independently_verified.

Do not store raw bank account numbers, authentication credentials, API secrets, or unnecessary personal data. Hashing a user-entered claim does not make it independently verified. Test fixtures and manual unverified records must never satisfy a production activation gate.

### Multi-currency balance

The ledger should maintain a separate balance for every account/currency pair:

- Settled and available balance.
- Reserved amount.
- Pending incoming amount.
- Pending outgoing amount.
- Currency precision and ledger version.

The ledger must not convert all balances into one base currency and treat the conversion as if the second currency were actually received. Any base-currency valuation is a reporting view only.

## 5. Transaction lifecycle

Use an explicit state machine:

proposed → quoted → awaiting_settlement → settled

Terminal alternatives are rejected, expired, and cancelled. A transition to settled is allowed only after both debit and credit legs have matching evidence and the acquired balance is final and available.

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
- No exchange may rely on an expired quote or a future-dated timestamp.
- A pending or provisional credit is not spendable.
- Both legs are final and the purchased balance is available before the event is settled.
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

Passing software tests alone is not enough to activate FX. Keep allow_fx=False until all gates are independently satisfied and a separate implementation decision is approved.

## 8. Suggested implementation sequence

- **Phase A — contracts:** add typed currency amounts, exchange proposals, evidence states, and schema-versioned fixtures.
- **Phase B — ledger:** add per-currency balances and atomic, append-only exchange events.
- **Phase C — validator:** require exact matching debit/credit evidence, finality, availability, and idempotency.
- **Phase D — replay:** test deterministic paper-only scenarios without adding private API access.
- **Phase E — review:** independently inspect the exact contract and evidence source before considering a separate activation proposal.

Do not implement FX routing or turn on allow_fx as part of the domain-model milestone.
