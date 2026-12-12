# Atlas Shariah Compliance Charter — Draft 0.1

**Engineering draft pending independent review by a qualified Shariah adviser. This is not a fatwa.**

## Purpose
Commercial return is subordinate to Shariah constraints. The project may research markets, but transaction authorization remains disabled unless the exact instrument, contract, ownership, settlement and execution path have been reviewed under an explicitly adopted methodology.

## Governance
- No AI model, developer, data provider or test may independently issue a Shariah ruling.
- A qualified adviser must approve the screening methodology and review the product, contract, settlement, possession and fees.
- Each review identifies instrument, transaction scope, reviewer, methodology, decision reference, dates and expiry/review trigger.
- Missing, stale, disputed, conditional, expired, unauthenticated or mismatched evidence is blocked.
- Passing a software check is not proof that a transaction is halal.

## Excluded by default
Interest-based borrowing, leverage, interest/swap charges, short selling, conventional options, futures, forwards, perpetual swaps, CFDs, binary options, spread betting, market manipulation, deception and insider trading.

## Asset classes
- **Equities:** only after an adviser approves a named screening methodology and the company passes business-activity and financial screens. Scholarly differences must be documented, not silently combined.
- **FX:** disabled until an adviser reviews the exact sarf workflow, currencies, settlement timing, possession, broker terms and fees.
- **Crypto:** research-only by default. Future authorization requires explicit asset-specific and transaction-specific review.
- **Commodities/other:** disabled until ownership, possession, delivery, subject matter and contract are reviewed.

## Ownership and possession
No sale may pass without recorded ownership and possession evidence. Labels such as "Islamic" or "swap-free" are insufficient on their own.

## Mixed activity and purification
No screening threshold or purification percentage is hard-coded. The adviser must select and document the standard, inputs, timing and process.

## Auditability and sign-off
Record policy version, instrument, transaction type, reviewer reference, evidence timestamp, decision and explanation. Policy changes are versioned and regression-tested. Before live use, obtain qualified review of the equity standard, named instruments, FX/crypto workflows if enabled, broker/custody/settlement/fees, dividends, purification and any client-money/agency arrangements.

## Software status
The present gate is a prototype. Review objects are not digitally signed or authenticated. FX and crypto are disabled by default; equities require a current instrument-specific review record. The demo does not create authentic adviser evidence or authorize real trading.
