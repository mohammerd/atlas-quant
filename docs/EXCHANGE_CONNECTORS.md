# Exchange connectors — Binance Spot and Bitget UTA

## Quidax Digital Assets Exchange

Implementation: `src/atlas_quant/execution/quidax_readonly.py`

This connector is an account/market read client only. It uses the documented Quidax Exchange Open API:
- `GET /api/v1/markets` and `GET /api/v1/markets/tickers` — public market metadata and tickers.
- `GET /api/v1/users/me/wallets` and `GET /api/v1/users/me/wallets/{currency}` — authenticated wallet reads.
- `GET /api/v1/users/me/orders?market=...&state=...&order_by=...` — one market/state order-list response.
- `GET /api/v1/users/me/orders/{order_id}` — order details by Quidax-assigned ID.

The client sends `Authorization: Bearer ...` on private GET requests and has no POST, PUT or DELETE method. It does not create orders, cancel orders, initiate transfers, deposits, withdrawals, wallet addresses or other writes. The order-list documentation describes pagination; `fetch_orders_page` returns the provider response unchanged and must not be treated as a complete order history until the documented page sequence is followed.

### Important credential boundary

Quidax's public developer-key guide currently describes creating an API key from a **merchant account**. It shows an optional IP address at key creation. The published API pages used by this client do not document a key-permission introspection endpoint comparable to Binance's API restrictions or Bitget's permission metadata. Therefore:

- The Atlas client is GET-only, but that does **not** prove the Bearer token itself is restricted to read-only access.
- Quidax's terms recommend IP restrictions and disabling withdrawal permissions on trading keys. Verify these controls in the account/merchant dashboard or directly with Quidax before connecting a token.
- Keep the token in host-side secret storage as `QUIDAX_API_KEY`; never place it in browser variables, source control, model context or chat.
- Do not connect a general-purpose token to a hosted service until its effective permissions, ownership and account type have been confirmed.
- The wallet response exposes separate `balance`, `locked` and `staked` values. Atlas preserves these raw values and does not assume a spendable-balance formula. A reconciliation layer must establish the exact orderable balance before a mandate snapshot can use it.

The SEC Nigeria public operator register lists Quidax Technologies Limited as a Digital Assets Exchange with approved status and a December 8, 2026 registration date. That is an operator-registration fact, not approval of an Atlas strategy, account, token or transaction. Re-check the live register before enabling any real order route:
- SEC registered operator record: https://sec.gov.ng/for-investors/find-a-registered-operator/?query=Quidax
- SEC registration announcement: https://www.sec.gov.ng/for-investors/keep-track-of-circulars/sec-nigeria-grants-approvals-to-digital-asset-exchanges-and-other-virtual-asset-service-providers/
- Quidax developer key guide: https://docs.quidax.io/docs/getting-your-developer-key
- Quidax wallet API: https://docs.quidax.io/reference/fetch-user-wallets
- Quidax order list: https://docs.quidax.io/reference/get-all-orders
- Quidax order details: https://docs.quidax.io/reference/get-an-order-details
- Quidax terms: https://quidax.io/legal/terms-of-use

**Current status:** no Quidax account is connected, no API key has been supplied to Atlas, and no order can be submitted through this client. The adapter is a first read-only qualification step only.

### Wallet normalization and live-order qualification

The normalizer in `src/atlas_quant/execution/quidax_account.py` preserves Quidax's raw `balance`, `locked`, `staked` and `converted_balance` values. It intentionally does not derive an available/spendable amount, and the resulting inventory cannot be passed to the mandate account-snapshot gate. Quidax's wallet response documents these raw fields, but not a balance field with the exact spendable semantics Atlas needs.

The same module exposes `QuidaxOrderExecutionCapabilities`. With the current public API documentation the live gate fails closed because:
- The create-order request lists market, side, order type, price and volume, but no documented Atlas client-order identifier or idempotency key.
- Order detail lookup uses Quidax's venue-generated order ID, not an Atlas client-order ID.
- API-key permission introspection is not documented for this merchant Bearer-key API.
- Cancellation is documented for limit orders; market-order cancellation is not documented. A future adapter profile is therefore limit-only unless Quidax documents more.

This matters for timeouts: Atlas must never repeat a POST just because it did not receive a response. Without a provider-supported idempotency key or safe lookup by the same client ID, an accepted-but-timed-out order can become ambiguous. Do not implement or enable a Quidax `BrokerAdapter` until Quidax confirms an idempotency/reconciliation mechanism and permission controls in writing. The current code contains no Quidax POST order method.

**Current scope:** read-only account connection only. No real account has been connected by Atlas yet, and neither client can create or cancel orders.

## Binance Spot

Implementation: `src/atlas_quant/execution/binance_readonly.py`

The client uses the Binance Spot REST API:
- `GET /api/v3/account` — balances and Spot account information.
- `GET /api/v3/openOrders` — open Spot orders.
- `GET /api/v3/myTrades` — recent fills for one symbol.
- `GET /sapi/v1/account/apiRestrictions` — permissions configured on this API key.
- `GET /api/v3/time` — server-time synchronization.

Private requests use signed HMAC SHA-256 query parameters and the `X-MBX-APIKEY` header. The client has no POST, PUT or DELETE method and its path allowlist excludes trade, transfer, deposit and withdrawal endpoints.

### Create a separate read-only key

1. In Binance, open API Management and create a dedicated key for Atlas.
2. Enable reading only. Do not enable Spot/Margin trading, Margin, Futures, Options, internal transfer, universal transfer or withdrawal.
3. Enable IP access restrictions and whitelist only the server's stable egress IP before using it outside a local test.
4. Do not reuse a key that another bot or service already uses.
5. Keep the API key and secret in server-side secret storage. Do not paste them into chat, commit them, put them in frontend variables or expose them to an LLM.

Atlas's `verify_read_only_permissions()` checks the API key's permission endpoint and fails closed if it detects trading, transfer or withdrawal capability. A failed check means do not connect that key.

## Bitget Unified Trading Account (UTA)

Implementation: `src/atlas_quant/execution/bitget_readonly.py`

The first Bitget client targets the current UTA V3 API:
- `GET /api/v3/account/info` — key permission type, enabled permission groups and IP whitelist.
- `GET /api/v3/account/settings` — confirms the account is in an active UTA mode (`unified` or `hybrid`).
- `GET /api/v3/account/assets` — UTA assets and available/locked/equity information.

Private requests use Bitget's HMAC-SHA256 + Base64 signature and the `ACCESS-KEY`, `ACCESS-SIGN`, `ACCESS-PASSPHRASE` and `ACCESS-TIMESTAMP` headers. Only the two explicit GET paths are allowlisted.

### Check the account mode before creating a key

Bitget maintains separate Classic and Unified Trading Account APIs. This client is UTA V3; it does not silently fall back to Classic endpoints. Bitget describes Classic as maintenance mode and recommends UTA, but do not migrate an account just for Atlas without checking your existing account and product setup first.

For a Bitget UTA key:
1. Create a separate API key for Atlas.
2. Grant UTA management read-only access only. Do not grant UTA trade read/write or management write scopes.
3. Do not grant UTA trading, transfer, withdrawal or copy-trading permissions. Atlas requires the permission list to contain only `uta_mgt`.
4. Bind a trusted, stable IP address. Atlas fails closed when the key has no IP whitelist.
5. Keep the API key, secret and passphrase in server-side secret storage. These are separate credentials; never disclose them in chat or source control.

`verify_read_only_permissions()` requires `permType=read-only`, exactly the UTA management read scope, and a non-empty IP whitelist. The report exposes only whether an IP whitelist is configured; it does not return the address values. `fetch_account_settings()` separately confirms an active UTA mode before reading balances.

### Verify a local UTA connection

Run the verifier from a trusted local terminal:

~~~bash
python -m scripts.verify_bitget_uta_readonly
~~~

When the three `BITGET_API_KEY`, `BITGET_API_SECRET` and `BITGET_API_PASSPHRASE` environment variables are not already supplied by a local secret manager, the script prompts for them without echoing the input. It prints permission and connectivity results only; it does not print balances, account IDs, IP addresses or save account data.

The UTA asset endpoint can return unified-account assets across product categories. A successful read does not prove that every reported balance is available for spot orders, nor does it qualify any trading strategy.

## Shared safety boundary

- Both adapters are read-only. They cannot submit/cancel orders or move funds.
- The Bitget local verifier checks key scopes, the configured IP whitelist, UTA account mode and read-only asset retrieval. It does not create an authenticated hosted account connection.
- No key is required for the historical Binance public-data downloader.
- Account reads prove connectivity and return exchange-reported data; they do not prove that balances are spot-only, settled, owned free of restrictions, or safe to trade.
- Atlas must separately reconcile available spot balances, locked assets, open orders, fills, fees and account mode before any trading capability is considered.
- No withdrawal, transfer, custody, margin, futures, options, perpetual or short-sale integration is in this V1 scope.
- A future trade-enabled key must be a separate credential with trade-only permission and withdrawals/transfers explicitly disabled. Do not enable such a key as part of this read-only milestone.
- Any live order path remains disabled until mandate persistence, a venue adapter, independent live ledger, risk gates, reconciliation, monitoring and controlled-canary gates pass.

## Official documentation

- Binance Spot REST API: https://developers.binance.com/en/docs/products/spot/rest-api
- Binance account information: https://developers.binance.com/en/docs/products/spot/rest-api/account
- Binance API key management: https://www.binance.com/en/support/faq/detail/360002502072
- Bitget UTA quick start and signing: https://www.bitget.com/docs/uta/quick-start
- Bitget UTA account assets: https://www.bitget.com/legacy-docs/uta/account/Get-Account
- Bitget account key permissions and account info: https://www.bitget.com/docs/catalog/account/account-settings
- Bitget UTA overview: https://www.bitget.com/docs/uta/Introduction
