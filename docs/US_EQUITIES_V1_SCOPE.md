# US equities V1 scope and data-provider evaluation

**Decision date:** 15 December 2026  
**Market selected:** United States listed equities  
**Data provider:** Not selected  
**Data rights:** Unverified; no provider is approved for product use  
**Execution scope:** Historical research and supervised paper observation only

## 1. V1 market boundary

Atlas will start with **daily end-of-day data for US-listed common stocks on Nasdaq and the New York Stock Exchange (NYSE)**, quoted in USD.

The first implementation is deliberately narrow:

- Primary-listed common shares on Nasdaq and NYSE.
- Daily bars only: raw open, high, low, close and traded share volume.
- Separate corporate-action records for stock splits and cash dividends.
- Stable internal instrument identity, with ticker and primary listing venue stored as time-aware attributes.
- Historical research and supervised paper observation only.

The first release excludes OTC securities, ETFs, ETNs, mutual funds, preferred shares, ADRs, options, futures, leverage, short selling, broker connections and live orders. Adding an instrument category or venue later requires an explicit scope and data-quality review.

A US listing does **not** make a security Shariah-compliant. Each instrument still requires current, exact-instrument Shariah review under the project's compliance policy. Missing, expired, disputed or mismatched evidence remains default-deny.

## 2. Data must be separated from accounting

Atlas must preserve three distinct datasets or views:

1. **Raw daily bars:** provider-native OHLCV, with no silent adjustment. These are the only bar prices eligible for historical paper-fill simulation.
2. **Corporate-action events:** stock splits and cash dividends, stored separately with source identity, event identity, dates and provider revision.
3. **Research adjustment views:** split-adjusted or total-return series, derived reproducibly from raw bars and action records. These are analytics views, not executable historical prices.

For a split, the future accounting layer must change share quantity and per-share cost basis without manufacturing a profit or loss. For a cash dividend, entitlement and cash credit must be separate events tied to the applicable ex-date and payment-date convention. A dividend-adjusted price series must never also be credited as cash.

Rights issues, spin-offs, mergers, delistings, symbol changes and any other unimplemented actions must be recorded as unsupported and block readiness. They must not be silently discarded.

The first contract implementation is in `src/atlas_quant/data/corporate_actions.py`. It provides typed split and dividend events, a typed unsupported-action record, an explicit coverage status and a deterministic snapshot digest. The digest detects changes to the captured payload; it does not authenticate the provider or prove that the provider's completeness claim is true. Ledger posting and portfolio accounting are intentionally not implemented by this contract.

## 3. Provider candidates checked on 15 December 2026

The following is a technical and licensing shortlist, not a provider approval.

| Provider | Relevant published capability | Published price signal | Main restriction or open question |
|---|---|---|---|
| Tiingo | US coverage includes NYSE and Nasdaq; daily raw and adjusted prices; split and dividend data; product page lists 80,000+ tickers and 60+ years of history | Individual Power: $30/month; internal-use commercial: $50/month; a separate redistribution/display package is listed from $250/month for startups | Standard plans are internal-use only. Obtain written terms for Atlas's private research, derived strategy calculations, any dashboard display and future customer access. |
| Massive (formerly Polygon) | US stock EOD data, reference data and corporate actions; published Basic tier lists two years of history | Basic: $0/month, with a five-call-per-minute limit; Stocks Business: $2,499/month | Individual terms are personal/non-commercial and restrict sharing and business use. Confirm commercial rights and the appropriate plan before use. |
| Alpha Vantage | Atlas already has a read-only `TIME_SERIES_DAILY` adapter, currently mapping raw/unadjusted OHLCV | Free access is available subject to provider limits; premium and business terms must be checked | The existing adapter does not ingest split/dividend events. Alpha Vantage directs business/commercial users to contact sales. |

Provider references:

- Tiingo EOD coverage and pricing: https://www.tiingo.com/products/end-of-day-stock-price-data
- Tiingo EOD schema and adjusted/raw fields: https://www.tiingo.com/documentation/end-of-day
- Tiingo corporate-action history: https://www.tiingo.com/products/corporate-actions
- Tiingo licensing and redistribution guidance: https://www.tiingo.com/documentation/
- Massive current stock pricing: https://massive.com/pricing
- Massive business stock pricing: https://massive.com/business-stocks
- Massive market-data terms: https://massive.com/legal/market-data-terms-of-service
- Massive redistribution guidance: https://massive.com/knowledge-base/article/how-can-i-redistribute-massives-market-data
- Alpha Vantage daily API documentation: https://www.alphavantage.co/documentation/
- Alpha Vantage market-data policy: https://www.alphavantage.co/realtime_data_policy/

### Current recommendation

Ask **Tiingo first** for a written startup quote and a representative US equity sample because its published EOD product brings prices, splits and dividends together and lists a startup redistribution option. Evaluate Massive as a second commercial benchmark, but its published business tier is materially more expensive. Keep Alpha Vantage as an existing internal adapter only; do not treat its raw daily feed as corporate-action-complete.

This is not a final selection. No data subscription should be purchased and no real provider adapter should be promoted until the provider answers the rights and coverage questions below in writing. A free or individual plan must not be repurposed for Atlas business use merely because its API technically works.

## 4. Written provider questions

Before committing to a provider, obtain written answers for the exact Atlas use case:

1. Can Atlas store the raw historical data and corporate-action records in a private research database and private Parquet snapshots?
2. Are non-display calculations, backtests, risk analytics and strategy-generated signals permitted? Are derived outputs subject to separate licensing?
3. Can Atlas display raw or adjusted prices, charts and corporate-action details in a private dashboard? What changes if access is later given to customers or other users?
4. What are the precise exchange, security-type and symbol-history boundaries? Are delisted securities and historical ticker changes included to reduce survivorship bias?
5. How far back do prices, splits and dividends go for the same instruments? Are ex-date, record-date, payment-date, split ratio and revision/correction fields supplied?
6. How are corrections and late corporate-action updates delivered? Can Atlas retain immutable snapshots and reproduce earlier research runs?
7. What are the rate limits, retention rules, attribution requirements, user entitlements, geographic restrictions and applicable third-party exchange fees?

The requested sample should contain raw daily bars and corresponding corporate-action records for the same symbols and historical period. The sample must include a documented split and cash dividend if the provider can supply them, plus any known unsupported event types. Do not commit paid or contract-restricted provider samples or API keys to Git.

## 5. Engineering exit conditions before a provider adapter

A US equity provider is not ready for production research until Atlas can demonstrate:

- Stable instrument identity that is not just a ticker symbol; the listing venue and symbol history must be retained.
- Raw daily OHLCV validation, including USD currency, duplicate-session detection, calendar-aware gap checks and provenance.
- A corporate-action snapshot whose declared coverage spans the full price history being assessed.
- Split and dividend events that match the correct instrument and have unique source event IDs and revision metadata.
- Fail-closed handling of partial or unknown corporate-action coverage, duplicate/conflicting events, out-of-range events and unsupported actions.
- A written data-rights record matching the intended use; technical connectivity alone never changes `data_rights_status=unverified`.
- Reproducible price and action snapshots with independent checksums.

Only after these conditions should the adapter and dataset-readiness report be connected to the research-promotion gate. Split/dividend effects on units, cost basis, entitlements, cash and the append-only paper ledger require their own reconciliation tests before paper-ledger promotion.

## 6. Safety and deployment boundary

US equity support does not change Atlas's transaction policy. Research and paper testing remain isolated. No broker credentials, private trading APIs, funded accounts, live orders, leverage, short selling or derivatives are introduced by this milestone.
