# Exchange connectors — Binance Spot and Bitget UTA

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
- `GET /api/v3/account/assets` — UTA assets and available/locked/equity information.

Private requests use Bitget's HMAC-SHA256 + Base64 signature and the `ACCESS-KEY`, `ACCESS-SIGN`, `ACCESS-PASSPHRASE` and `ACCESS-TIMESTAMP` headers. Only the two explicit GET paths are allowlisted.

### Check the account mode before creating a key

Bitget maintains separate Classic and Unified Trading Account APIs. This client is UTA V3; it does not silently fall back to Classic endpoints. Bitget describes Classic as maintenance mode and recommends UTA, but do not migrate an account just for Atlas without checking your existing account and product setup first.

For a Bitget UTA key:
1. Create a separate API key for Atlas.
2. Grant UTA management read-only access only.
3. Do not grant UTA trading, transfer, withdrawal or copy-trading permissions.
4. Bind a trusted IP address where possible.
5. Keep the API key, secret and passphrase in server-side secret storage. These are separate credentials; never disclose them in chat or source control.

`verify_read_only_permissions()` checks that Bitget reports `permType=read-only` and rejects keys with UTA trading or withdrawal permissions. It also returns the configured IP whitelist for review.

## Shared safety boundary

- Both adapters are read-only. They cannot submit/cancel orders or move funds.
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
