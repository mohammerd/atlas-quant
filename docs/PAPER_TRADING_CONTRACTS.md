# Paper-trading domain contracts

## Purpose

These contracts define the data exchanged between Atlas's strategy, governance, risk, paper execution, portfolio and audit layers. They are immutable Python dataclasses with validation at construction time.

They are not a broker API and do not send or route real orders.

## Event flow

1. A strategy creates an `OrderIntent` with a typed `TradeProposal`, quantity, quote currency, strategy version, timestamp and optional reference price.
2. The Shariah policy evaluates the embedded `TradeProposal`. A software pass remains only a configured policy result, not a religious ruling.
3. The independent risk layer records a `RiskDecision` with the exact rules and rejection codes applied.
4. Only the paper simulator may create a `PaperOrder` and one or more `PaperFill` records.
5. The ledger updates `CashBalance` and `Position` records and produces an immutable `PortfolioSnapshot`.
6. Each state change is traceable through an `AuditEvent`.

A strategy cannot set a risk decision to approved, create a fill or change portfolio balances.

## Contract rules

- Quantities, prices, fees, balances and portfolio values use finite `Decimal` values. Binary floating-point inputs are rejected.
- All timestamps must be timezone-aware and are normalized to UTC.
- V1 positions are long-only. Cash balances cannot reserve more funds than are settled.
- An order fill cannot exceed its intent quantity. Filled orders must be completely filled; rejected orders cannot contain fills; partially filled cancelled orders preserve their fill summary.
- Fees are denominated in the fill's quote currency in V1. Multi-currency fee conversion is not implemented.
- Portfolio snapshot collections are immutable tuples and cannot contain duplicate currency or instrument records.
- Approved risk decisions have no rejection codes; rejected decisions must contain at least one explicit code.
- Audit payloads must be valid standard JSON objects. Non-standard constants such as NaN and Infinity are rejected.
- A portfolio snapshot's equity and exposure are supplied by the ledger after valuation; the contract does not silently convert different currencies or invent FX rates.

## Boundaries and next work

This milestone defines types and invariants only. It does not implement the state machine, ledger persistence, risk rules, Shariah integration orchestration, simulator, idempotency store or dashboard APIs. Those are subsequent roadmap milestones and must consume these contracts rather than bypass them.

See `docs/ROADMAP.md` for the seven-day V1 delivery sequence.
