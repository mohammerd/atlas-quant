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

The execution package has no exchange SDK dependency, network client, credential storage, deposit, withdrawal, wallet or signing API. A trusted application host injects a BrokerAdapter implementation. The adapter contract exposes only submit, fetch/reconcile and cancel. The adapter must map Atlas client IDs to venue idempotency/client-order fields and normalize venue responses.

## Not yet production-enabled

This PR provides the execution contracts, local persistence adapter and service boundary. It does **not** include a live exchange adapter, credential onboarding, authenticated HTTP endpoints, production PostgreSQL persistence, account-balance/position synchronization, streaming fills, fee/settlement reconciliation, or production operational monitoring for the local halt. It does not connect live balances to the existing paper ledger.

Before using real funds, the next steps are:

1. Implement and qualify at least one provider adapter against venue sandbox/testnet and contract tests.
2. Integrate read-only account/balance/position sync and explicit market-data freshness with the existing risk context.
3. Reconcile every venue execution, fee, partial fill and cancellation into a separate live-account ledger; do not write broker fills into the paper ledger.
4. Replace the local SQLite repository with a workspace-scoped PostgreSQL implementation and apply trusted OIDC/JWT authentication and authorization.
5. Add secret-manager backed API credentials, least-privilege trading-only keys, withdrawal/transfer permissions disabled, IP restrictions where supported, and an operational halt drill.
6. Run failure injection for timeouts, duplicate requests, out-of-order updates, venue outages, partial fills, clock skew and stale market data.

Until those steps pass, this is execution infrastructure groundwork, not a production-ready route to a live account. Never test a new adapter with real-money credentials before its testnet and reconciliation suites pass.

## TradeMemory and Vibe-Trading

Atlas uses TradeMemory Protocol as a design reference for outcome-aware recall and tamper-evident history. The Atlas implementation is native and workspace-scoped; it does not import TradeMemory's single-tenant server, MCP tools, or decision-quality score. Only trusted host services should record outcomes that have already been reconciled and closed.

Atlas uses Vibe-Trading as a reference for its plan/ground/execute/validate research workflow and broker lifecycle concepts. No Vibe-Trading runtime or broker code is copied into this PR. Strategy research continues to use Atlas's existing backtest, walk-forward and portfolio engines. Research agents cannot use the live execution service.

## Deployment and persistence warning

SQLiteExecutionRepository is intended for local development and single-process testing. It is not a multi-user hosted database or a tamper-proof audit service. The repository protocol is the seam for a PostgreSQL implementation. Do not expose the local database file or any private broker adapter through the current API until workspace authentication, tenant isolation and production persistence are complete.
