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

## Candidate future transaction types — not enabled

The following are candidates for a separate product/review track. They must not
be enabled by market-data availability alone.

### Actual spot currency exchange (sarf)

Atlas keeps `allow_fx=False`. A future sarf workflow must prove that the user
pays with owned cash, both currencies are exchanged under the applicable
currency rules, and the exact purchased currency is credited to an account
where the user can dispose of it. A recognised bank-credit process may involve
a normal operational settlement interval, but the customer must not re-trade
the credited currency before the credit becomes effective. The contract must
not include broker margin/borrowing, interest, swaps/rollovers, CFDs, forwards,
futures, short selling or net-only price-difference settlement.

An FX price feed is not evidence of currency ownership. The current Alpha
Vantage FX adapter supplies OHLC reference prices only; it cannot prove
delivery, bank-account credit, or possession. The current
`same_session_settlement` and `fx_sarf_review_confirmed` fields are
caller-supplied booleans, not authenticated settlement evidence. They must not
be treated as proof that money was actually exchanged or credited. A future
FX design needs a versioned evidence record for both currency legs, settlement
finality, actual account credit and the customer's ability to withdraw or use
the received currency. Do not change `allow_fx` until the exact bank/broker
contract, debit/credit workflow, settlement finality, fees and withdrawal
rights have been independently reviewed.

### Allocated gold and physical commodities

Allocated gold is a possible separate spot product when each purchased unit is
real and identifiable, the seller owns and possesses it, spot payment and valid
physical or constructive possession are established, and the buyer can take
delivery or dispose of the allocated holding. An unallocated balance, CFD,
cash-settled price exposure, futures contract or paper claim is not equivalent
to allocated gold.

Other commodities require the same asset-and-contract review: identified
goods, seller ownership/possession, valid delivery rights and payment structure.
A genuine Salam workflow would be a different contract with its own conditions;
it must not be represented as an ordinary futures contract. Atlas currently
keeps `allow_commodities=False`.

Reference framework for adviser review:
- AAOIFI SS 1, [Trading in Currencies](https://estandards.aaoifi.com/aaoifi-standards/ss-1-trading-in-currencies).
- AAOIFI SS 57, [The Gold Standard](https://estandards.aaoifi.com/aaoifi-standards/ss-57-the-gold-standard).
- IIFA, [Qabd (Taking Possession), Resolution 53 (4/6)](https://iifa-aifi.org/en/32405.html).
- IIFA, [Currency Trading, Resolution 102 (5/11)](https://iifa-aifi.org/en/33433.html).
- IIFA, [Financial Markets, Resolution 63 (1/7)](https://iifa-aifi.org/en/32438.html).
- IIFA, [International Commodities and their Trading Standards, Resolution 147 (5/16)](https://iifa-aifi.org/en/2180.html).

These standards and resolutions provide a framework, not an automatic approval
for any particular broker, venue, token, currency pair or software strategy.

## Ownership and possession
No sale may pass without recorded ownership and possession evidence. Labels such as "Islamic" or "swap-free" are insufficient on their own.

## Mixed activity and purification
No screening threshold or purification percentage is hard-coded. The adviser must select and document the standard, inputs, timing and process.

## Auditability and sign-off
Record policy version, instrument, transaction type, reviewer reference, evidence timestamp, decision and explanation. Policy changes are versioned and regression-tested. Before live use, obtain qualified review of the equity standard, named instruments, FX/crypto workflows if enabled, broker/custody/settlement/fees, dividends, purification and any client-money/agency arrangements.

## Software status
The present gate is a prototype. Review objects are not digitally signed or authenticated. FX remains disabled. Crypto spot is enabled by default for cash-funded paper trading; exact-instrument review is optional unless `require_crypto_spot_review=True`. Equities still require current instrument-specific review evidence. Futures and other derivatives remain blocked. The demo does not create authentic adviser evidence or authorize real-money trading.
