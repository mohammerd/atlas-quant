# Atlas Shariah Compliance Charter — Draft 0.1

**Engineering draft pending independent review by a qualified Shariah adviser. This is not a fatwa.**

## Purpose
Commercial return is subordinate to Atlas's versioned policy. Cash-funded crypto spot is enabled for paper trading by default without mandatory per-token adviser review; equities and any transaction scope configured for review remain gated on current, exact-instrument evidence. The software also enforces funding, ownership, possession and transaction-structure checks. This default is a project policy choice, not a fatwa.

## Governance
- No AI model, developer, data provider or test may independently issue a Shariah ruling.
- A qualified adviser should approve equity screening methodology and review any product, contract, venue or transaction scope that Atlas places under an adviser-review requirement. Expansion beyond crypto spot requires separate qualified review before the policy is changed.
- Each review identifies instrument, transaction scope, reviewer, methodology, decision reference, dates and expiry/review trigger.
- For scopes that require review, missing, stale, disputed, conditional, expired, unauthenticated or mismatched evidence is blocked. Any review record supplied is validated against the exact instrument and spot scope.
- Passing a software check is not proof that a transaction is halal.

## Excluded by default
Interest-based borrowing, leverage, interest/swap charges, short selling, conventional options, futures, forwards, perpetual swaps, CFDs, binary options, spread betting, market manipulation, deception and insider trading.

## Asset classes
- **Equities:** only after an adviser approves a named screening methodology and the company passes business-activity and financial screens. Scholarly differences must be documented, not silently combined.
- **FX:** disabled until an adviser reviews the exact sarf workflow, currencies, settlement timing, possession, broker terms and fees.
- **Crypto spot:** enabled by default in Atlas's software policy (`allow_crypto=True`) for cash-funded paper trading. An individual adviser review is optional by default; setting `require_crypto_spot_review=True` makes it mandatory for each exact instrument. This is a project policy setting, not a blanket religious ruling for all tokens or venues. Cash funding, no borrowing/leverage, no interest/swap charges, and ownership/possession before selling remain required. Futures, forwards, options, perpetuals, CFDs and short selling remain excluded pending a separate qualified review and explicit policy change.
- **Commodities/other:** disabled until ownership, possession, delivery, subject matter and contract are reviewed.

## Ownership and possession
No sale may pass without recorded ownership and possession evidence. Labels such as "Islamic" or "swap-free" are insufficient on their own.

## Mixed activity and purification
No screening threshold or purification percentage is hard-coded. The adviser must select and document the standard, inputs, timing and process.

## Auditability and sign-off
Record policy version, instrument, transaction type, reviewer reference, evidence timestamp, decision and explanation. Policy changes are versioned and regression-tested. Before live use, obtain qualified review of the equity standard, named instruments, FX/crypto workflows if enabled, broker/custody/settlement/fees, dividends, purification and any client-money/agency arrangements.

## Software status
The present gate is a prototype. Review objects are not digitally signed or authenticated. FX remains disabled. Crypto spot is enabled by default for cash-funded paper trading; exact-instrument review is optional unless `require_crypto_spot_review=True`. Equities still require current instrument-specific review evidence. Futures and other derivatives remain blocked. The demo does not create authentic adviser evidence or authorize real-money trading.
