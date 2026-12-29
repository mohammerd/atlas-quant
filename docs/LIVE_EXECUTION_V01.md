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
- Submission requires matching request, deterministic gate result and host-generated account/market evidence, a fresh pre-trade result, an unexpired human approval, an account-bound broker adapter and an inactive workspace kill switch.
- The authenticated API exposes Testnet-only preview, human-confirmed execute, stable-client-ID reconcile and human-cancel routes. The browser sends order terms and an explicit confirmation only; it cannot supply balances, marks, risk decisions or mandate authorization.
- Account valuation evidence is stored with the proposal and included in the execution fingerprint. Submission rechecks that exact evidence fingerprint, account identity, permissions, market freshness and risk gates before it can claim the order for one submission.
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

These valuation points are not daily PnL. Atlas has a protected baseline-capture endpoint for a precision scheduler; the endpoint accepts a signed account observation only during the first five minutes of a UTC day. It re-verifies the connected Binance Spot Testnet account and persists an immutable baseline only when the signed account response and every required direct USDT mark pass the existing freshness and valuation checks. Each baseline is bound to its exact source snapshot ID/hash and server-side credential fingerprint. A uniqueness constraint prevents a retry from replacing the day's original baseline. A missed scheduler window, late account response, missing/stale mark, unpriceable asset, changed credential fingerprint or unsupported account environment leaves the daily baseline unavailable; a midday user-triggered refresh is never promoted to a daily baseline. The endpoint requires a production-only `CRON_SECRET`. No automatic schedule is enabled in this deployment: the connected Vercel team is on Hobby, whose legacy daily Cron can run at any point in the scheduled hour and is not retried after a failed invocation; the Schedules beta also requires a 15-minute Hobby jitter window. Both are too imprecise for this five-minute evidence window. A scheduler with minute-level timing must be configured before automated daily baselines can be considered active. Until a valid baseline and complete activity coverage are both established, daily loss and order counts remain unknown.

The valuation can be converted into the existing account-bound mandate snapshot, but daily loss and orders-today are deliberately separate inputs from a trusted history service. Both fields can remain unknown; mandate authorization then blocks the order with explicit evidence-unavailable rejection codes instead of treating missing history as zero. Daily loss and the order-count cap apply to both buys and sells. Current balances and a ticker snapshot do not establish a daily-loss baseline or a complete order count.

The current exchange activity endpoint is diagnostic only. Binance Spot REST trade-history queries are symbol-scoped, so a single-symbol response cannot prove full-account order-count or PnL coverage. Bitget UTA now has an account-wide Spot history collector that reads order and fill pages without a symbol filter, cross-links every fill to its order and fails closed on malformed records, repeated cursors or page-limit exhaustion. Bitget documents a 90-day history horizon and a 30-day maximum query window for these endpoints; cancelled order records are retained for only two hours. The collector therefore reports fill coverage separately from order coverage and marks order history incomplete when the requested window falls outside that two-hour cancelled-order retention window. This collector is not yet wired into an independent account ledger or mandate authorization, and it does not by itself establish daily risk values.

## Not yet production-enabled

The repository contains encrypted Binance Spot and Bitget UTA account onboarding, including Binance Spot Testnet and Bitget UTA Demo environment selection, PostgreSQL execution persistence, Binance and Bitget Spot broker adapters, a Binance Testnet-only trusted adapter factory, immutable account-bound standing mandates, and provider-fill reconciliation.

The authenticated Binance Spot Testnet API now supports a supervised per-order path: preview current host-derived evidence, then an authenticated human action that persists an account-bound proposal, records the operator approval and submits once. The same service exposes stable-client-ID reconciliation and human cancellation. Order requests are restricted to USDT-quoted crypto Spot, cash-funded, unleveraged long-only buys and sells, one unresolved Atlas order at a time, an active exclusive-control Testnet session, and a workspace kill switch. Production and Bitget order submission are not exposed by these routes.

The session returns `execution_ready=false` for autonomous/standing-mandate authority because a full UTC-day baseline and complete independent account-history evidence are not established. The supervised path uses the session opening equity for a clearly labelled session-loss guard and Atlas order attempts for its short-window order limits; it does not claim this is a complete daily-loss ledger. The pre-trade record stores the signed-account valuation, exact market marks, baseline/session identity, available balances, locked exposure and the stated history limitation. This evidence is fingerprinted and rechecked at submission. Browser- or agent-supplied account snapshots and `PreTradeDecision` objects are never trusted.

Bitget UTA Demo account connection, account-wide Spot history collection and a trusted account-bound broker factory are implemented. However, a trusted Bitget Demo order API path remains intentionally disabled until all UTA product exposure and balances can be independently valued and reconciled; Bitget UTA includes more than Spot-only balances.

The API has not yet been qualified against a real Binance Testnet account, and no Testnet order is claimed as placed. Real exchange fills must remain separate from the paper ledger. The agent worker and standing mandates remain disabled for venue execution.

Before using real funds, the next steps are:

1. Complete the authenticated Binance Spot Testnet order route, review its CI and security checks, and qualify the full lifecycle against the real Testnet: order submit, duplicate requests, timeout recovery, partial fills, cancellation races, pagination, fee assets and exchange-side reconciliation.
2. Add a trusted scheduled or continuously running account activity collector, complete historical symbol/order/fill coverage and immutable UTC-day baselines. Until then, daily loss and daily order counts remain unavailable; do not treat session-loss or incomplete history as UTC daily risk.
3. Build a separately reconciled live-account ledger for executions, fees, partial fills, balances and realized/unrealized PnL. Do not write broker fills into the paper ledger.
4. Qualify Bitget UTA Demo portfolio valuation across every UTA product, then expose a Demo-only order path with the same provider-neutral contract and independent risk controls.
5. Deploy the agent worker only after its live authority is restricted to verified standing mandates; add least-privilege keys, disabled withdrawals/transfers, IP restrictions where supported, and an operational halt drill.
6. Run failure injection for timeouts, duplicate requests, out-of-order updates, venue outages, partial fills, clock skew and stale market data.

Until Testnet and reconciliation qualification passes, Atlas is not a production-ready route to a live account. Never test a new adapter with real-money credentials before its Testnet and reconciliation suites pass.



## Evidence-backed execution readiness

The workspace-admin `GET /api/v1/workspaces/{workspace_id}/execution/readiness` endpoint validates the active Testnet session, opening snapshot and content hash, account/credential identity, current hash-covered account valuation, Spot symbol-universe evidence, open-order state, the daily baseline and workspace halt. It reports the supervised Binance Spot Testnet order path separately from full execution readiness. A fresh exclusive-control session can enable human-confirmed Testnet ordering, while `execution_ready` remains false and autonomous/production order submission remains disabled until UTC daily baselines and complete account-wide activity evidence are independently reconciled. Missing daily loss and order counts remain null; they are never replaced with zero.

## TradeMemory and Vibe-Trading

Atlas uses TradeMemory Protocol as a design reference for outcome-aware recall and tamper-evident history. The Atlas implementation is native and workspace-scoped; it does not import TradeMemory's single-tenant server, MCP tools, or decision-quality score. Only trusted host services should record outcomes that have already been reconciled and closed.

Atlas uses Vibe-Trading as a reference for its plan/ground/execute/validate research workflow and broker lifecycle concepts. Strategy research continues to use Atlas's existing backtest, walk-forward and portfolio engines. Research agents cannot use the live execution service.

## Deployment and persistence warning

`SQLiteExecutionRepository` is intended for local development and single-process testing. It is not a multi-user hosted database or a tamper-proof audit service. Hosted execution must use the PostgreSQL repository, authenticated workspace authorization and host-built private broker adapters.


## Daily account activity reconciliation status

The backend now contains a pure reconciliation primitive for reconstructing Spot asset balances from a UTC baseline plus exchange fills, including commissions charged in base, quote or a third asset. It rejects incomplete order/fill feeds, mismatched fill-to-order identifiers, unexpected activity symbols and any unexplained closing-balance difference.

This primitive is not yet wired into an API route, mandate authorization or order submission. Its complete-scope mode requires a persisted historical Spot symbol registry covering symbols that were listed during the interval, including symbols later halted or delisted. A single current `exchangeInfo` response or the currently held assets are not sufficient proof. The new exchange-info reader provides current metadata only; it must feed a durable registry before it can support daily risk.

Until that registry, complete per-symbol order/fill collection, current/baseline valuation and a reliable scheduled or continuously running collector are implemented and tested together, `daily_loss` and `orders_today` remain unavailable and mandate execution must fail closed. The pure reconciliation helper does not itself grant execution authority.
