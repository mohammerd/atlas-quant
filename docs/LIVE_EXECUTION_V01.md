# Atlas V0.1 live execution foundation

**Mode:** human approval required for every live order  
**Venue:** provider-agnostic adapter contract  
**Agent authority:** no live order submission or approval

## What is implemented

Atlas now has a separate execution domain. It does not convert the paper ledger into a broker client.

- ExecutionRequest validates a proposed market or limit spot order using the existing OrderIntent domain type and Decimal quantities/prices.
- The proposal is fingerprinted with the exact deterministic PreTradeDecision. That decision must contain both the existing policy and risk results.
- Proposals are persisted per workspace as awaiting_approval or blocked. A blocked proposal cannot be approved.
- Only a human actor can approve, and approval is bound to the exact fingerprint with a short expiry.
- Submission requires the same request and gate evidence, a fresh pre-trade result, an unexpired human approval, and an inactive workspace kill switch.
- Every submission gets a stable Atlas client order ID. A timeout or malformed acknowledgement becomes unknown; Atlas does not blindly submit again. The caller must reconcile by that same client order ID.
- Normalized broker receipts preserve open, partial-fill, fill, cancellation, rejection and unknown states. Reconciled executed quantity cannot move backwards or exceed the original request.
- Cancellation is a separate human-initiated operation. The halt prevents new submissions; it does not automatically cancel venue orders that are already open, which must be reviewed and cancelled separately.
- Order transitions and halt changes are written to SHA-256 chained local audit events.
- Trade outcome memory is workspace-scoped, append-only and idempotent by closed-trade ID. Its event chain can be verified independently.

## Preserved transaction boundaries

The V0.1 live request is restricted to spot, cash-funded, long-only orders. Borrowing, leverage, margin, short selling, interest/swap charges and derivatives remain excluded. Sell proposals require confirmed ownership. Atlas continues to use its existing instrument policy and risk engine; execution cannot override either result.

The provider-neutral execution service depends only on the BrokerAdapter contract. The Binance implementation uses the existing signed Binance Spot client and exposes only Spot order submission, lookup, cancellation and fill reads. It does not expose deposit, withdrawal, transfer, margin, futures or wallet-signing operations. A trusted application host must construct the adapter with the exact verified account credentials and credential fingerprint, then inject it only after authorization and risk checks.

## Binance Spot Testnet account onboarding

The Accounts screen and backend API default new Binance connections to Spot Testnet and expose Production as an explicit, separate selection. Bitget remains Production-only and defaults to Production when the environment is omitted. The chosen environment is included in the encrypted credential payload and its credential fingerprint; account refresh and activity requests reconstruct the client from that authenticated environment value. Existing encrypted Binance records without an environment value continue to resolve to Production.

Binance Spot Testnet does not expose the production `/sapi/v1/account/apiRestrictions` endpoint. For Testnet only, Atlas first verifies the signed `GET /api/v3/account` response and requires `canTrade: true` (and `SPOT` in `permissions` when that field is returned). This only verifies account-level Spot capability, not that the specific API key can write orders.

A separate, explicit **Verify Testnet key** action calls the signed `POST /api/v3/order/test` endpoint with a small `BTCUSDT` market-buy validation request using `quoteOrderQty=10`. Binance validates the request but does not send it to the matching engine; Atlas records successful key-write validation only after that endpoint returns successfully. This action does not place an order or use a production API key. Production continues to use the existing API restriction and IP-restriction verification.

Create Testnet API keys on [Binance Spot Testnet](https://testnet.binance.vision/), not in Production API Management. Binance documents that Spot Testnet funds are virtual, cannot be transferred in or out, and Testnet data/order state can be reset. Testnet is for integration testing only; its account snapshots must never be represented as real portfolio capital.

## Not yet production-enabled

The repository now contains encrypted Binance Spot and Bitget UTA account onboarding, PostgreSQL execution persistence, a Binance Spot broker adapter, and an explicit Binance Spot Testnet endpoint mode. The Testnet mode uses `https://testnet.binance.vision`; it rejects `/sapi` calls because the Spot Test Network supports only `/api` endpoints. Production remains the default client environment. Testnet keys must be created on Binance's Spot Test Network and must never be mixed with production credentials.

This adapter is not yet wired to authenticated live-order HTTP routes. The repo still needs the trusted adapter factory, complete proposal/approval/submit/reconcile/cancel API flow, live account snapshot-to-risk integration, Bitget broker adapter, worker deployment, and end-to-end failure-injection qualification. Account reads and persisted snapshots do not yet form a complete, independently reconciled live portfolio ledger. Live exchange fills must remain separate from the paper ledger.

Before using real funds, the next steps are:

1. Qualify the Binance adapter against Spot Testnet, including duplicate submission, timeout, partial-fill, cancellation and fee-reconciliation cases.
2. Implement the trusted account-bound adapter factory and authenticated proposal, approval, submit, reconcile and cancel endpoints.
3. Integrate current account balances, positions, open orders and market-data freshness into trusted deterministic pre-trade risk checks.
4. Reconcile every venue execution, fee, partial fill and cancellation into a separate live-account ledger; do not write broker fills into the paper ledger.
5. Implement and qualify the Bitget UTA broker adapter against the same provider-neutral contract.
6. Deploy the agent worker only after its live execution authority is restricted to verified standing mandates; add least-privilege keys, disabled withdrawals/transfers, IP restrictions where supported, and an operational halt drill.
7. Run failure injection for timeouts, duplicate requests, out-of-order updates, venue outages, partial fills, clock skew and stale market data.

Until those steps pass, this is execution infrastructure groundwork, not a production-ready route to a live account. Never test a new adapter with real-money credentials before its testnet and reconciliation suites pass.

## TradeMemory and Vibe-Trading

Atlas uses TradeMemory Protocol as a design reference for outcome-aware recall and tamper-evident history. The Atlas implementation is native and workspace-scoped; it does not import TradeMemory's single-tenant server, MCP tools, or decision-quality score. Only trusted host services should record outcomes that have already been reconciled and closed.

Atlas uses Vibe-Trading as a reference for its plan/ground/execute/validate research workflow and broker lifecycle concepts. No Vibe-Trading runtime or broker code is copied into this PR. Strategy research continues to use Atlas's existing backtest, walk-forward and portfolio engines. Research agents cannot use the live execution service.

## Deployment and persistence warning

SQLiteExecutionRepository is intended for local development and single-process testing. It is not a multi-user hosted database or a tamper-proof audit service. The repository protocol is the seam for a PostgreSQL implementation. Do not expose the local database file or any private broker adapter through the current API until workspace authentication, tenant isolation and production persistence are complete.
