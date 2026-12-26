# Atlas single-owner automated V1 roadmap

**Direction approved by the project owner:** 24 December 2026  
**Scope:** one verified human owner, one connected broker or exchange account, and deterministic strategy automation under an explicit human-approved mandate.

This document supersedes the older roadmap statements that categorically exclude live trading. It does not declare Atlas ready for real-money execution. The current repository still has a human-approval-per-order execution foundation, no live venue adapter, no live-account ledger or production credential manager. Neon Managed Better Auth JWT verification and allowlisted Atlas identity provisioning are now implemented in source, but are not yet configured in a production deployment.

## 1. Product boundary

Atlas V1 is a personal quantitative research and automated execution system for the owner's own account. The first live integration is one venue and one account. It is not a third-party broker, copy-trading service, public signal service, custody product, or multi-user investment platform.

Automation means that a deterministic, versioned strategy can submit orders without a separate human click for every order, but only while a human-approved mandate is valid. The mandate is the authority boundary. It fixes the strategy version, instrument allowlist, quote currency, order and exposure limits, maximum slippage, market-data freshness, order frequency, and expiry. Any change to these terms requires a new human approval.

LLMs may inspect research, explain evidence, and propose strategy or configuration changes. They must not approve mandates, alter an active mandate, raise limits, override policy or risk decisions, select arbitrary instruments, access private credentials, or call a broker adapter directly. The risk and policy gates remain deterministic and outside the model.

## 2. V1 market and account scope

- Preserve US equities as the primary research market. No equity provider is approved yet; data rights, stable instrument history, exchange calendars and complete corporate-action records remain release gates.
- The owner already uses Binance and Bitget; Quidax is also being evaluated as a Nigeria-registered venue. Atlas has GET-only account readers for Quidax, Binance Spot and Bitget UTA V3. No account has been connected yet. The Quidax developer key guide requires a merchant account, and its documented endpoints do not expose key-scope introspection; confirm account access, IP restriction and withdrawal controls before connecting a key. The exact Binance product and Bitget account mode also require verification.
- The first connector is restricted to a single human-owned account and a documented instrument allowlist. It must not accept credentials for another person's account.
- Transactions remain cash-funded, spot, long-only and unleveraged. No margin, borrowing, short sales, forwards, futures, options, perpetuals, CFDs, swaps or interest-bearing products.
- Deposits, withdrawals, transfers, wallet address creation, signing, custody and client-fund handling are not part of V1. Atlas must not expose endpoints or tools for them.
- Public multi-user access is a later release and is permitted only after production authentication, authorization, tenant isolation, private storage, backup/restore, security monitoring, legal review and data-entitlement controls pass.

## 3. Data workstream

### Crypto spot history for pipeline acceptance

Use the paginated downloader in scripts/download_binance_spot_history.py to capture a date-bounded BTCUSDT daily series, then ETHUSDT after BTC passes. It writes canonical CSV plus a checksum sidecar under .atlas/datasets/, which is git-ignored.

Example:

~~~bash
python -m pip install -e ".[dev,research,data,crypto]"
python -m scripts.download_binance_spot_history \
  --symbol BTCUSDT --quote USDT --interval 1d \
  --start 2020-01-01T00:00:00Z \
  --end 2026-12-24T00:00:00Z
~~~

The end timestamp is exclusive. After download, run `atlas data check-binance-history --input .atlas/datasets/BTCUSDT-1d.csv` before analysis. This technical gate verifies the manifest-backed candle sequence and blocks missing, extra or unfinished fixed-interval candles; it does not establish data rights or instrument suitability. Then run DuckDB/Parquet profiling, baseline backtests, walk-forward evaluation, a benchmark comparison and the existing historical paper replay. Retain the exact CSV checksum, retrieval time, provider endpoint, range, parameters and limitations with each experiment.

**Rights boundary:** Binance Public Data terms are not the same as the MIT license on helper code. The current data terms provide a limited non-commercial/personal-trading permission for use on the owner's own account and exclude customer-facing or other commercial data services absent separate written permission. Atlas leaves data_rights_status=unverified; a manifest checksum does not create a data licence. Do not publish or commit the downloaded data, redistribute it, expose it to customers, train third-party models on it, or use it for commercial Atlas features without the required written rights.

### US equities and supplementary data

US equities remain the primary product research track. Do not treat an Alpha Vantage raw daily series as corporate-action complete. Before equity acceptance, select a provider that supplies raw daily bars, point-in-time instrument identity, listing/delisting history, calendar coverage, and complete split/dividend events under a written licence matching the intended storage, research, display and customer use.

SEC EDGAR submissions/XBRL may provide company filings and fundamentals; it is not an OHLCV feed. FRED may add macroeconomic series after checking source-specific terms. Nasdaq Data Link WIKI/PRICES is an old frozen history, not a live feed; verify the specific dataset rights before use.

All private raw data, provider samples, API responses and credentials remain outside Git. Store local datasets under ignored paths and retain only non-sensitive schemas, code and rights documentation in the repository.

## 4. Trading mandate contract

A mandate must be human-approved and immutable. Minimum fields:

- mandate ID, owner/workspace, strategy ID and exact strategy version;
- explicitly allowed instruments and one quote currency;
- maximum order notional, maximum position notional and maximum gross exposure;
- maximum daily loss, maximum orders per day and maximum price deviation/slippage;
- maximum market-data age and pre-trade decision age;
- start time, expiry, approver identity and approval timestamp;
- revocation state and an append-only audit record.

Each order must pass all of the following independently:

1. The mandate is authentic, active, unexpired and not revoked.
2. Workspace, strategy, strategy version, instrument and quote currency match exactly.
3. The exact intent hash matches the intent evaluated by the existing deterministic pre-trade gates.
4. Compliance/policy and risk checks both pass; stale, missing or mismatched evidence blocks.
5. The fresh account snapshot confirms available cash and position ownership.
6. Price deviation, order notional, resulting position, gross exposure, daily loss and order-count limits remain within mandate.
7. The execution kill switch is clear and the venue instrument is tradable.

A mandate is not a guarantee that every order will fill or that a strategy will make money. Human revocation must stop new orders. Open venue orders require separate reconciliation and, when necessary, explicit cancellation.

The deterministic authorization contract in `src/atlas_quant/execution/mandates.py` now has persistent workspace-scoped approval and revocation records through `src/atlas_quant/api/trading_mandate_store.py` and the `/trading-mandates` API. Owner/admin actions bind approval to the exact immutable mandate fingerprint; each approval and revocation is recorded in a hash-chained event history. The API now verifies Neon Managed Better Auth JWTs against the branch-specific JWKS and resolves the verified account into Atlas identity/workspace records. Production use still requires the correct branch Auth/database environment and the owner's explicit email allowlist. A trusted host-side authorization bridge in `src/atlas_quant/api/mandate_authorization.py` now verifies the stored approval/revocation audit and applies the deterministic mandate policy to a host-derived request, pre-trade result and account snapshot. It returns an authorization decision only; it is not exposed as an API tool, agent tool or broker route and does not submit orders. It is not yet connected to `ExecutionService`, a venue adapter, a reconciled live-account snapshot provider or a separate live ledger. The existing per-order human approval flow remains the only execution path until those integrations and all later release gates are completed and audited.

## 5. Exchange/broker connection sequence

1. **Select one account and venue.** Confirm the account belongs to the owner and check the venue's current local regulatory status and API terms.
2. **Read-only connection.** Retrieve account balances, open orders, recent fills, market metadata and price freshness. Validate response parsing, pagination, rate limits and reconciliation without any trade permission.
3. **Least-privilege trading key.** Enable order creation only after the read-only phase passes. Disable withdrawal/transfer permissions in the venue control panel, restrict key use by IP when supported, store secrets only in a server-side secret manager, and never send them to an LLM or browser.
4. **Venue qualification.** Verify symbol mapping, precision, minimum sizes/notional, fees, time-in-force, market/limit semantics, idempotency, cancel semantics and order-status reconciliation. Use a venue sandbox if the venue actually provides one; do not assume a sandbox exists.
5. **Independent live ledger.** Store venue account snapshots, orders, executions, commissions/fees, timestamps and reconciliation differences separately from the paper ledger. Never invent fills or treat an acknowledgement as a fill.
6. **Shadow and failure tests.** Test stale prices, partial fills, duplicate events, process restarts, API timeouts after venue acceptance, out-of-order updates, rate limits, clock skew, insufficient funds, venue halts and kill-switch operation.
7. **Canary release.** The owner explicitly enables a small, bounded live mandate after all preceding gates pass. Each order is automatic only inside that mandate. The owner can halt immediately; no automatic increase in risk or capital is permitted.
8. **Operational review.** Reconcile every venue order and fill, measure actual fees and slippage, and publish only evidence-backed results. No profitability or performance claim is allowed without robust out-of-sample and live evidence.

## 6. Exchange connector sequence

Quidax, Binance Spot and Bitget UTA V3 have read-only account readers. Quidax is the first venue under local regulatory evaluation: the SEC Nigeria register lists Quidax Technologies Limited as an approved Digital Assets Exchange, but the API key must still be confirmed as available for the owner's account and restricted appropriately. The Quidax reader only performs GET requests; it cannot verify the bearer token's permissions. Its wallet normalizer preserves raw balance, locked, staked and converted-balance fields without inventing spendable funds, and a fail-closed capability gate blocks live order routing until documented client-order idempotency/reconciliation and API-key permission verification exist. Market orders are excluded from a future Quidax adapter profile unless cancellation is documented. Binance and Bitget account/product modes also remain unverified. No account is connected yet.

- **Binance Spot:** signed USER_DATA reads for account balances, open orders and recent fills, plus an API-key restrictions endpoint. Atlas verifies that reading is enabled and rejects keys with trading, transfer, margin, futures, options or withdrawal permissions. See [EXCHANGE_CONNECTORS.md](EXCHANGE_CONNECTORS.md).
- **Bitget:** the initial implementation targets UTA V3, not Classic. It reads UTA account assets, account mode and key permission metadata. Atlas requires permType=read-only, exactly the UTA management read scope, a configured IP whitelist, and an active unified/hybrid account mode. UTA assets remain account-wide and are not treated as a spot-only spendable balance. A local verifier is available at `python -m scripts.verify_bitget_uta_readonly`.
- Both keys should be IP-restricted where supported and stored only in server-side secret storage. Never put API secrets in source control, browser variables or LLM context.
- If the Bitget account is still Classic, stop at read-only qualification and confirm the account mode before implementing a Classic compatibility adapter. Do not silently fall back between account types.

Official references:
- Binance Spot REST API: https://developers.binance.com/en/docs/products/spot/rest-api
- Binance API key permissions: https://developers.binance.com/en/docs/products/spot/rest-api
- Bitget UTA REST API: https://www.bitget.com/docs/uta/rest-api
- Bitget UTA account assets: https://www.bitget.com/legacy-docs/uta/account/Get-Account
- Bitget UTA signing and key permissions: https://www.bitget.com/docs/uta/quick-start

See [EXCHANGE_CONNECTORS.md](EXCHANGE_CONNECTORS.md) for key setup and exact read-only boundaries.

## 7. Release gates and sequence

| Milestone | Deliverable | Must pass before |
| --- | --- | --- |
| D1: real-data ingestion | Date-bounded downloader, canonical validation, immutable manifest, rights note, BTC and ETH history snapshots | Research acceptance |
| D2: research qualification | Baselines, fees/slippage, chronological walk-forward, out-of-sample report, paper replay with same checksum | Strategy review |
| E1: mandate domain | Human approval/revocation persistence, immutable mandate fingerprint, audit history, independent authorization tests | Automated execution |
| E2: account read-only | One account connection, balance/order/fill snapshots, encrypted secret storage, reconciliation | Trading key |
| E3: venue adapter | Spot orders, idempotency, cancel/status reconciliation, precision/fees/partial fills, contract and failure tests | Sandbox/canary |
| E4: live controls | Separate ledger, live RiskContext, hard caps, persistent kill switch, monitoring, backups and recovery drill | Real-money canary |
| E5: personal V1 canary | One owner, one venue/account, explicitly approved bounded mandate, small risk budget and measured order evidence | Wider personal use |
| M1: multi-user security | Neon Auth deployment configuration, tenant isolation, hosted PostgreSQL, private artefacts, operational and legal review | Any external user |
| M2: commercial data rights | Written provider rights for storage, derived outputs, display and redistribution as applicable | Customer-facing data features |

The old 9 January private-beta date is not authority to skip these gates. Dates should be reset after D1/E1 scope and venue choice are verified. If a gate is incomplete, keep the relevant feature disabled.

## 8. Explicit non-goals

No custody, deposit/withdrawal, account transfer, funds pooling, third-party accounts, unrestricted LLM execution, strategy self-modification, leverage, margin, short selling, derivatives, public multi-user trading, or unverified commercial data rights.

No claim that Atlas is profitable, production-safe, regulated, or connected to a broker until the exact evidence exists.
