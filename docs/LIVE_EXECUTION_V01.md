# Atlas V0.1 live execution foundation

**Venue:** Binance Spot Testnet first; provider-neutral adapter contract  
**Per-order authority:** human approval in the V0.1 execution service  
**Agent authority:** no direct broker credentials or direct order-submission access

## What is implemented

Atlas has a separate execution domain. It does not convert the paper ledger into a broker client.

- `ExecutionRequest` validates a proposed market or limit spot order using the existing `OrderIntent` domain type and Decimal quantities/prices.
- The proposal is fingerprinted with the exact deterministic `PreTradeDecision`. That decision must contain both the existing policy and risk results.
- Proposals are persisted per workspace as `awaiting_approval` or `blocked`. A blocked proposal cannot be approved.
- Per-order approval is bound to the exact fingerprint with a short expiry. A separate standing-mandate domain supports human-approved, account-bound authority and deterministic policy evaluation.
- Submission requires matching request and gate evidence, a fresh pre-trade result, an unexpired approval, and an inactive workspace kill switch.
- Every submission gets a stable Atlas client order ID. A timeout or malformed acknowledgement becomes `unknown`; Atlas does not blindly submit again. The caller must reconcile by that same client order ID.
- Normalized broker receipts preserve open, partial-fill, fill, cancellation, rejection and unknown states. Reconciled executed quantity cannot move backwards or exceed the original request.
- Cancellation is a separate human-initiated operation. The halt prevents new submissions; it does not automatically cancel venue orders that are already open, which must be reviewed and cancelled separately.
- Provider fills and original-asset fees are persisted idempotently in a separate execution ledger. Order transitions and halt changes are written to SHA-256 chained audit events.
- Trade outcome memory is workspace-scoped, append-only and idempotent by closed-trade ID. Its event chain can be verified independently.

## Preserved transaction boundaries

The V0.1 live request is restricted to spot, cash-funded, long-only orders. Borrowing, leverage, margin, short selling, interest/swap charges and derivatives remain excluded. Sell proposals require confirmed ownership. Atlas continues to use its existing instrument policy and risk engine; execution cannot override either result.

The provider-neutral execution service depends only on the `BrokerAdapter` contract. The Binance implementation exposes only Spot order submission, lookup, cancellation and fill reads. It does not expose deposit, withdrawal, transfer, margin, futures or wallet-signing operations. Agents do not receive the service or broker adapter.

## Binance Spot Testnet account onboarding

The Accounts screen and backend API default new Binance connections to Spot Testnet and expose Production as an explicit, separate selection. Bitget supports Production and UTA Demo as distinct environments; omitted Bitget environment values continue to default to Production for backward compatibility. UTA Demo credentials must be created in Bitget Demo mode and every Demo REST request includes the required `paptrading: 1` header. The selected environment is stored inside the encrypted credential payload. Existing encrypted Binance and Bitget records without an environment value continue to resolve to Production.

Binance Spot Testnet does not expose the production `/sapi/v1/account/apiRestrictions` endpoint. For Testnet only, Atlas verifies the signed `GET /api/v3/account` response and requires `canTrade: true` (and `SPOT` in `permissions` when that field is returned). This verifies account-level Spot capability, not whether the specific API key can write orders.

The explicit **Verify Testnet key** action calls signed `POST /api/v3/order/test` with a fixed BTCUSDT market-buy validation request using `quoteOrderQty=10`. Binance validates the request but does not send it to the matching engine. This action does not place an order.

## Trusted Testnet adapter construction

The API host now has an internal factory for constructing a `BinanceSpotBrokerAdapter` from one exact workspace-owned connection. Before returning an adapter, it requires the connection to be active and unrevoked, checks the stored Testnet verification evidence, decrypts the credentials server-side, verifies the stored credential fingerprint, pins the client to Testnet, synchronizes server time, rechecks account-level Spot capability, and repeats the non-executing order-permission test.

The Binance Testnet adapter is bound to the connection ID and credential fingerprint. A separate `build_bitget_demo_adapter` factory now binds a Bitget UTA Demo adapter to its own connection and environment-scoped credential fingerprint. It re-verifies both separate keys, their Spot-only permissions, IP allowlists, same-UID ownership and active UTA mode immediately before returning the adapter. Both factories are host-only; neither is a public order endpoint nor submits an order by itself. Tests use mocked exchange clients; a real Testnet/Demo order lifecycle has not yet been qualified.

Create Testnet API keys on [Binance Spot Testnet](https://testnet.binance.vision/), not in Production API Management. Testnet funds are virtual and cannot be transferred to or from Production. Testnet data and order state can be reset. Its account snapshots must never be represented as real portfolio capital.

## Trusted Binance Spot valuation primitives

The Testnet client can now request exact Spot marks through the selected client's own environment. The price reader uses Binance `GET /api/v3/ticker/24hr`, validates the complete requested symbol set, and rejects missing, duplicate, unrequested or non-positive marks. It returns an immutable snapshot tagged with the source environment and the oldest exchange-provided `closeTime` among the marks. The valuation builder rejects snapshots tagged Production and checks mark age against that exchange timestamp; it does not silently mix Production marks into Testnet account risk.

The host-side valuation builder uses the signed account response and those fresh marks to value every non-zero balance in one quote currency. Any non-quote asset without a direct market against that quote currency blocks valuation. It includes locked asset units in equity and gross exposure, but records only free base units as available for a new sell. `Position.available_quantity` now carries this distinction into the RiskEngine: locked base units remain exposed but cannot be offered for a second sell. Available quote cash is derived from the free quote balance; locked quote funds are not spendable.

Each Binance Testnet account refresh now persists a hash-covered valuation point alongside the balance/open-order snapshot: connection and credential identity, capture time, mark time, exact requested price marks, per-asset free/locked quantities and quote values, total equity, and gross exposure. If any mark or balance fails strict validation, the account snapshot is still retained but its valuation status is explicitly unavailable and no numeric equity is emitted. Production Binance and Bitget snapshots are marked unsupported by this Testnet-only valuation path.

These valuation points are not daily PnL. Atlas has a protected baseline-capture endpoint for a precision scheduler; the endpoint accepts a signed account observation only during the first five minutes of a UTC day. It re-verifies the connected Binance Spot Testnet account and persists an immutable baseline only when the signed account response, the complete current Spot symbol universe and every required direct USDT mark pass the existing freshness and valuation checks. The source snapshot includes the sorted symbol/base/quote mapping, and its content hash covers that registry seed together with the account assets and valuation. Each baseline is bound to its exact source snapshot ID/hash and server-side credential fingerprint. A uniqueness constraint prevents a retry from replacing the day's original baseline. A missed scheduler window, late account response, missing/stale mark, unpriceable asset, changed credential fingerprint or unsupported account environment leaves the daily baseline unavailable; a midday user-triggered refresh is never promoted to a daily baseline. The endpoint requires a production-only `CRON_SECRET`. No automatic schedule is enabled in this deployment: the connected Vercel team is on Hobby, whose legacy daily Cron can run at any point in the scheduled hour and is not retried after a failed invocation; the Schedules beta also requires a 15-minute Hobby jitter window. Both are too imprecise for this five-minute evidence window. A scheduler with minute-level timing must be configured before automated daily baselines can be considered active. Until a valid baseline and complete activity coverage are both established, daily loss and order counts remain unknown.

The valuation can be converted into the existing account-bound mandate snapshot, but daily loss and orders-today are deliberately separate inputs from a trusted history service. Both fields can remain unknown; mandate authorization then blocks the order with explicit evidence-unavailable rejection codes instead of treating missing history as zero. Daily loss and the order-count cap apply to both buys and sells. Current balances and a ticker snapshot do not establish a daily-loss baseline or a complete order count.

The daily baseline now preserves the Spot symbol universe observed alongside the 00:00–00:05 UTC account snapshot. This is a historical registry seed, not a complete registry by itself: order reconciliation must also account for symbols introduced later in the day and retain symbols that were subsequently halted or delisted. No collector has yet persisted those intervening universe changes continuously.\n\nThe current exchange activity endpoint is diagnostic only. Binance Spot REST trade-history queries are symbol-scoped, so a single-symbol response cannot prove full-account order-count or PnL coverage. Bitget UTA now has an account-wide Spot history collector that reads order and fill pages without a symbol filter, cross-links every fill to its order and fails closed on malformed records, repeated cursors or page-limit exhaustion. Bitget documents a 90-day history horizon and a 30-day maximum query window for these endpoints; cancelled order records are retained for only two hours. The collector therefore reports fill coverage separately from order coverage and marks order history incomplete when the requested window falls outside that two-hour cancelled-order retention window. This collector is not yet wired into an independent account ledger or mandate authorization, and it does not by itself establish daily risk values.

## Not yet production-enabled

The repository contains encrypted Binance Spot and Bitget UTA account onboarding, including Binance Spot Testnet and Bitget UTA Demo environment selection, PostgreSQL execution persistence, Binance and Bitget Spot broker adapters, a Binance Testnet-only trusted adapter factory, immutable account-bound standing mandates, and provider-fill reconciliation.

The execution service lifecycle is not yet exposed through authenticated proposal, approval, submit, reconcile and cancel HTTP routes. The authenticated session API opens, inspects and closes a credential-bound Binance Spot Testnet session. Opening it captures a fresh signed account snapshot, validates a complete USDT valuation, records the contemporaneous Spot symbol universe and stores immutable baseline equity; it requires no existing open orders and an explicit dedicated-account acknowledgement. The initial V0.1 session is deliberately restricted to BTC/USDT and accounts whose only non-zero assets are BTC and USDT. A new `POST /sessions/{session_id}/refresh-evidence` route rechecks the account, validates the same-day UTC baseline and credential identity, fetches bounded BTCUSDT order/fill history, and persists the reconciliation result. It can report daily loss and order count only when both feeds are complete and exact BTC/USDT/USDT-fee balance movements reconcile. That evidence is scoped to Atlas's permitted BTC/USDT market; it is not a claim of complete Binance exchange-wide history. The authenticated readiness endpoint validates the persisted evidence but still returns `execution_ready=false` and `order_submission_enabled=false` because the order lifecycle and trusted pre-trade context are not yet wired. Peak-equity updates are also not yet wired. Current account balances, open orders, positions, market-data freshness, session loss and order limits must be derived from verified account and ledger data. The API must never accept a browser- or agent-supplied `PreTradeDecision` or account snapshot as trusted evidence.

The hosted account snapshot is not yet a complete independently reconciled live portfolio ledger. Live exchange fills must remain separate from the paper ledger. Trusted Binance Testnet and Bitget UTA Demo broker factories now exist, but authenticated order API routes and the full account-snapshot-to-risk pipeline are still missing. The agent worker is not qualified or deployed for live execution.

Before using real funds, the next steps are:

1. Bind the persisted BTC/USDT session evidence to a trusted RiskContext resolver. Derive current positions, free cash, daily loss, order count, recent-order times, cooldown, peak equity and fresh market-data timestamps from the signed account and persisted snapshots; reject missing, stale or inconsistent evidence.
2. Add authenticated proposal, human approval, submit, reconcile and human-cancel routes. Keep request parsing and deterministic policy/risk evaluation server-side; never accept pre-trade decisions or account snapshots from the browser or model.
3. Bind per-order approval to the exact account connection and credential fingerprint. Construct a short-lived Binance Testnet adapter inside the trusted API host for each operation, and recheck the workspace halt and approval immediately before submission.
4. Qualify the complete Binance Spot Testnet lifecycle, including duplicate requests, timeouts, partial fills, cancellation races, pagination and fee reconciliation against the real Testnet.
5. Build a separately reconciled live-account ledger for executions, fees, partial fills, balances and realized/unrealized PnL. Do not write broker fills into the paper ledger.
6. Qualify Bitget UTA Demo valuation, account-wide activity history and order lifecycle independently against the same provider-neutral contract. Do not reuse Binance risk evidence for Bitget.
7. Deploy the agent worker only after its live authority is restricted to verified standing mandates; add least-privilege keys, disabled withdrawals/transfers, IP restrictions where supported, and an operational halt drill.
8. Run failure injection for timeouts, duplicate requests, out-of-order updates, venue outages, partial fills, clock skew and stale market data.

Until those steps pass, Atlas has execution infrastructure groundwork, not a production-ready route to a live account. Never test a new adapter with real-money credentials before its Testnet and reconciliation suites pass.

## TradeMemory and Vibe-Trading

Atlas uses TradeMemory Protocol as a design reference for outcome-aware recall and tamper-evident history. The Atlas implementation is native and workspace-scoped; it does not import TradeMemory's single-tenant server, MCP tools, or decision-quality score. Only trusted host services should record outcomes that have already been reconciled and closed.

Atlas uses Vibe-Trading as a reference for its plan/ground/execute/validate research workflow and broker lifecycle concepts. Strategy research continues to use Atlas's existing backtest, walk-forward and portfolio engines. Research agents cannot use the live execution service.

## Deployment and persistence warning

`SQLiteExecutionRepository` is intended for local development and single-process testing. It is not a multi-user hosted database or a tamper-proof audit service. Hosted execution must use the PostgreSQL repository, authenticated workspace authorization and host-built private broker adapters.


## Daily account activity reconciliation status

The backend contains a pure reconciliation primitive for reconstructing Spot asset balances from a UTC baseline plus exchange fills, including commissions charged in base, quote or a third asset. It rejects incomplete order/fill feeds, mismatched fill-to-order identifiers, unexpected activity symbols and any unexplained closing-balance difference.

The first authenticated evidence route is now wired for the deliberately narrow BTC/USDT Testnet session scope. It verifies the stored daily baseline, current connection fingerprint, signed account balances, zero open orders and bounded BTCUSDT orders/fills. It persists the exact activity evidence and reports `daily_loss` and `orders_today` only when order and fill pagination are complete and the baseline plus fills (including fee assets) exactly explain the closing BTC/USDT balances. An incomplete page, unsupported non-zero asset, open order, stale or mismatched baseline, or unexplained balance movement leaves the evidence unavailable. The readiness endpoint revalidates the stored evidence hashes and session/account identities.

This is not full exchange-wide activity coverage. The session is restricted to BTC/USDT, rejects other non-zero account assets, and requires the owner to acknowledge that the account is dedicated to Atlas with no manual or other-bot trading during the session. That acknowledgement is an operational constraint, not a technical lock on the exchange account. Expanding beyond BTC/USDT requires an independently maintained historical market registry, complete per-symbol order/fill collection for every allowed market, and a full asset valuation/reconciliation path. The new exchange-info reader provides current metadata only; it is not proof of all markets that existed during the interval.

The evidence route does not yet feed the deterministic RiskEngine or authorize an order. Until a trusted resolver converts validated session balances, market marks, daily loss, order history, peak equity and cooldown state into a fresh pre-trade context—and authenticated order lifecycle routes use that context—`execution_ready` and order submission must remain disabled.
