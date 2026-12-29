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

The Binance Testnet adapter is bound to the connection ID and credential fingerprint. A separate `build_bitget_demo_adapter` factory now binds a Bitget UTA Demo adapter to its own connection and environment-scoped credential fingerprint. It re-verifies both separate keys, their Spot-only permissions, IP allowlists, same-UID ownership and active UTA mode immediately before returning the adapter. Both factories are host-only. The authenticated Binance Testnet order API described below uses the Binance factory; the Bitget Demo factory is not yet exposed through an order lifecycle route. The API tests use mocked exchange clients; a live venue order has not been placed or verified as part of this repository work.

Create Testnet API keys on [Binance Spot Testnet](https://testnet.binance.vision/), not in Production API Management. Testnet funds are virtual and cannot be transferred to or from Production. Testnet data and order state can be reset. Its account snapshots must never be represented as real portfolio capital.

## Trusted Binance Spot valuation primitives

The Testnet client can now request exact Spot marks through the selected client's own environment. The price reader uses Binance `GET /api/v3/ticker/24hr`, validates the complete requested symbol set, and rejects missing, duplicate, unrequested or non-positive marks. It returns an immutable snapshot tagged with the source environment and the oldest exchange-provided `closeTime` among the marks. The valuation builder rejects snapshots tagged Production and checks mark age against that exchange timestamp; it does not silently mix Production marks into Testnet account risk.

The host-side valuation builder uses the signed account response and those fresh marks to value every non-zero balance in one quote currency. Any non-quote asset without a direct market against that quote currency blocks valuation. It includes locked asset units in equity and gross exposure, but records only free base units as available for a new sell. `Position.available_quantity` now carries this distinction into the RiskEngine: locked base units remain exposed but cannot be offered for a second sell. Available quote cash is derived from the free quote balance; locked quote funds are not spendable.

Each Binance Testnet account refresh now persists a hash-covered valuation point alongside the balance/open-order snapshot: connection and credential identity, capture time, mark time, exact requested price marks, per-asset free/locked quantities and quote values, total equity, and gross exposure. If any mark or balance fails strict validation, the account snapshot is still retained but its valuation status is explicitly unavailable and no numeric equity is emitted. Production Binance and Bitget snapshots are marked unsupported by this Testnet-only valuation path.

These valuation points are not daily PnL. Atlas has a protected baseline-capture endpoint for a precision scheduler; the endpoint accepts a signed account observation only during the first five minutes of a UTC day. It re-verifies the connected Binance Spot Testnet account and persists an immutable baseline only when the signed account response, the complete current Spot symbol universe and every required direct USDT mark pass the existing freshness and valuation checks. The source snapshot includes the sorted symbol/base/quote mapping, and its content hash covers that registry seed together with the account assets and valuation. Each baseline is bound to its exact source snapshot ID/hash and server-side credential fingerprint. A uniqueness constraint prevents a retry from replacing the day's original baseline. A missed scheduler window, late account response, missing/stale mark, unpriceable asset, changed credential fingerprint or unsupported account environment leaves the daily baseline unavailable; a midday user-triggered refresh is never promoted to a daily baseline. The endpoint requires a production-only `CRON_SECRET`. No automatic schedule is enabled in this deployment: the connected Vercel team is on Hobby, whose legacy daily Cron can run at any point in the scheduled hour and is not retried after a failed invocation; the Schedules beta also requires a 15-minute Hobby jitter window. Both are too imprecise for this five-minute evidence window. A scheduler with minute-level timing must be configured before automated daily baselines can be considered active. Until a valid baseline and complete activity coverage are both established, daily loss and order counts remain unknown.

The valuation can be converted into the existing account-bound mandate snapshot, but daily loss and orders-today are deliberately separate inputs from a trusted history service. Both fields can remain unknown; mandate authorization then blocks the order with explicit evidence-unavailable rejection codes instead of treating missing history as zero. Daily loss and the order-count cap apply to both buys and sells. Current balances and a ticker snapshot do not establish a daily-loss baseline or a complete order count.

The daily baseline now preserves the Spot symbol universe observed alongside the 00:00–00:05 UTC account snapshot. This is a historical registry seed, not a complete registry by itself: order reconciliation must also account for symbols introduced later in the day and retain symbols that were subsequently halted or delisted. No collector has yet persisted those intervening universe changes continuously.

The current exchange activity endpoint is diagnostic only. Binance Spot REST trade-history queries are symbol-scoped, so a single-symbol response cannot prove full-account order-count or PnL coverage. Bitget UTA now has an account-wide Spot history collector that reads order and fill pages without a symbol filter, cross-links every fill to its order and fails closed on malformed records, repeated cursors or page-limit exhaustion. Bitget documents a 90-day history horizon and a 30-day maximum query window for these endpoints; cancelled order records are retained for only two hours. The collector therefore reports fill coverage separately from order coverage and marks order history incomplete when the requested window falls outside that two-hour cancelled-order retention window. This collector is not yet wired into an independent account ledger or mandate authorization, and it does not by itself establish daily risk values.

## Authenticated Binance Spot Testnet order path

The API now exposes authenticated routes under `/api/v1/workspaces/{workspace_id}/execution`:

- `POST /orders/submit` accepts an order intent and an explicit Testnet confirmation. It does not accept client-supplied account balances, prices, risk decisions or pre-trade approvals.
- `POST /orders/{order_id}/reconcile` queries the existing stable Atlas client order ID and reconciles provider fills.
- `POST /orders/{order_id}/cancel` requires a separate human confirmation and cancels the unfilled remainder.

The submit handler is limited to Binance Spot Testnet, USDT-quoted Spot pairs and an active credential-bound Testnet session. The API host reconstructs the signed account state and fresh marks, requires all exchange open orders to be cleared, verifies the opening snapshot hash, and reconciles every current asset balance against the session's opening asset vector plus Atlas-persisted fills and fees. Any unexplained difference, unresolved Atlas order, stale mark, changed credential fingerprint, inactive connection or active kill switch blocks the request.

Risk evaluation is server-side. The current manual Testnet route applies a $1,000 maximum order notional, 20% instrument allocation, 100% gross exposure, 2% loss from the session opening equity, 10% session drawdown, 8 orders per hour, a 30-second cooldown and a 60-second market-data age limit. The loss baseline in this route is the opening equity of the active execution session; it is **not** a verified UTC-day P&L baseline. Each successful proposal is persisted with its exact account connection ID and credential fingerprint, then receives a per-order human approval before a trusted short-lived adapter is constructed and the stable client order ID is submitted. Retries return the existing order and do not blindly send another order.

An active session cannot be closed while one of its account-bound orders is awaiting approval, submitting, unknown, submitted or partially filled. Operators must first reconcile, fill or cancel the outstanding order. A kill switch stops new submissions; it does not itself cancel exchange orders.

The readiness response now distinguishes route availability from qualification: `order_submission_route_enabled` is true, while `execution_ready` and `order_submission_enabled` remain false until the broader daily-history and account-wide activity evidence is complete. Each individual Testnet submit still performs the strict session-balance reconciliation described above. The route is an explicit human-confirmed Testnet path, not a Production or autonomous-agent execution path.

## Not yet production-enabled

The repository contains encrypted Binance Spot and Bitget UTA account onboarding, including Binance Spot Testnet and Bitget UTA Demo environment selection, PostgreSQL execution persistence, Binance and Bitget Spot broker adapters, trusted account-bound Binance Testnet and Bitget Demo adapter factories, immutable account-bound standing mandates, provider-fill reconciliation, and authenticated human-confirmed Binance Testnet order routes.

The first executable route is deliberately narrower than the platform architecture. It is Binance Spot Testnet only. Bitget UTA Demo has account connection, account activity and a trusted broker factory, but it does not yet have a separately validated whole-account UTA valuation/session ledger wired into the submit route. Production Binance and Production Bitget orders remain unavailable. Standing-mandate autonomous submission and agent-worker execution remain unavailable.

The hosted account snapshot is not yet a complete independently reconciled live portfolio ledger for daily P&L or multi-venue risk. The Testnet order path reconciles session-start balances plus Atlas's persisted fills before each submission, but it does not establish a verified UTC-day loss baseline or a full historical account-wide order count. Live exchange fills must remain separate from the paper ledger. A session must remain dedicated to Atlas: manual exchange trades, other bots, transfers or other unrecorded balance changes cause the exact session asset-vector reconciliation to fail closed.

Before using real funds, the next steps are:

1. Complete and operationalize the UTC-day baseline scheduler, retain historical Spot symbol-universe changes, and reconcile complete account-wide order/fill evidence for daily loss and daily order count. Keep missing values unavailable rather than defaulting them to zero.
2. Qualify the full Binance Spot Testnet lifecycle against the actual Testnet, including duplicate requests, accepted-but-timed-out submissions, partial fills, cancellation races, pagination, third-asset fees, reconnects and session recovery.
3. Build an independently reconciled Bitget UTA Demo portfolio/session valuation covering every UTA product exposure and fee currency, then wire the Bitget Demo broker into the same authenticated order and reconciliation contract.
4. Build the separate live-account ledger for executions, fees, partial fills, balances, transfers/cashflows and realized/unrealized PnL. Do not write broker fills into the paper ledger.
5. Qualify Production credentials and environment separation only after Testnet and Demo suites pass; maintain least-privilege Spot-only keys, disabled withdrawals/transfers and IP restrictions where supported.
6. Enable autonomous execution only after the standing-mandate path is wired end-to-end, verifies immutable human approvals and revocations, and restricts each agent to the exact account, instruments, strategy, order types, limits and expiry approved.
7. Run failure injection for timeouts, duplicate requests, out-of-order updates, venue outages, partial fills, clock skew, stale market data, session closure and emergency-stop operations.

Until those steps pass, Atlas has a human-confirmed Binance Testnet execution path, not a production-ready route to a live account. Never test a new adapter with real-money credentials before its Testnet and Demo reconciliation suites pass.

## TradeMemory and Vibe-Trading

Atlas uses TradeMemory Protocol as a design reference for outcome-aware recall and tamper-evident history. The Atlas implementation is native and workspace-scoped; it does not import TradeMemory's single-tenant server, MCP tools, or decision-quality score. Only trusted host services should record outcomes that have already been reconciled and closed.

Atlas uses Vibe-Trading as a reference for its plan/ground/execute/validate research workflow and broker lifecycle concepts. Strategy research continues to use Atlas's existing backtest, walk-forward and portfolio engines. Research agents cannot use the live execution service.

## Deployment and persistence warning

`SQLiteExecutionRepository` is intended for local development and single-process testing. It is not a multi-user hosted database or a tamper-proof audit service. Hosted execution must use the PostgreSQL repository, authenticated workspace authorization and host-built private broker adapters.


## Daily account activity reconciliation status

The backend contains a pure daily reconciliation primitive for reconstructing Spot asset balances from a UTC baseline plus exchange fills, including commissions charged in base, quote or a third asset. It rejects incomplete order/fill feeds, mismatched fill-to-order identifiers, unexpected activity symbols and any unexplained closing-balance difference. The authenticated Binance Testnet order route currently uses a separate session-ledger check before each manual order: it compares the signed current asset vector with the immutable session opening asset vector plus the complete Atlas fills persisted for that session.

The daily reconciliation primitive is not yet wired into mandate authorization or the live Testnet order route as a UTC-day risk source. Its complete-scope mode requires a persisted historical Spot symbol registry covering symbols that were listed during the interval, including symbols later halted or delisted. A single current `exchangeInfo` response or the currently held assets are not sufficient proof. The new exchange-info reader provides current metadata only; it must feed a durable registry before it can support daily risk.

Until that registry, complete per-symbol order/fill collection, current/baseline valuation and a reliable scheduled or continuously running collector are implemented and tested together, UTC-day `daily_loss` and `orders_today` remain unavailable and mandate execution must fail closed. The session-ledger check in the manual Testnet path does not replace this UTC-day reconciliation and does not itself grant autonomous or Production execution authority.
