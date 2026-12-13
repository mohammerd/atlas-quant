# Paper strategy proposal engine

## Purpose

`PaperStrategyRunner` converts a strategy's long/cash target allocation into one typed `OrderIntent`. It does not place an order, accept an order, call the ledger, or bypass either pre-trade gate.

The strategy is passed only a validated, immutable history ending at the signal bar. The intent timestamp and reference price come from that final bar. The runner requires the portfolio snapshot and any existing position mark to be consistent with the same final bar.

## Supported V1 scope

- One instrument, venue, timeframe and quote currency per proposal.
- Spot-only transaction proposals.
- Long/cash target weights from 0 to 1.
- Explicit strategy ID and version.
- Deterministic signal and intent IDs derived from the strategy version, target order, governance inputs and supplied historical bars; an unchanged signal remains deduplicated when the snapshot timestamp or ID changes.
- A configurable minimum notional threshold to avoid tiny rebalances.
- The instrument quote currency must equal the portfolio base currency. Multi-currency target-weight calculation requires a future explicit conversion-rate contract.

## Local CLI

Create a paper-only account with starting cash:

```bash
atlas paper account-create \
  --database .atlas/paper.sqlite \
  --account-id research-demo \
  --base-currency USD \
  --opening-cash 10000
```

Generate a long/cash strategy proposal from a validated canonical CSV:

```bash
atlas paper propose \
  --database .atlas/paper.sqlite \
  --account-id research-demo \
  --input datasets/your-instrument.csv \
  --strategy moving-average \
  --strategy-version 1.0.0 \
  --fast-window 20 \
  --slow-window 50
```

The command writes a `pending_review` paper order and audit event when a buy/sell intent is generated. Repeating an identical signal is idempotent. A hold signal creates no order. Non-base-currency balances and positions require explicit `--fx-rate CURRENCY=BASE_RATE` arguments to construct the portfolio snapshot.

The CLI output explicitly reports that risk and Shariah evaluations have **not** been run. It never accepts or executes the order. Until a separate workflow records both approvals, the ledger must keep the order pending or reject it. This first CLI slice supports one instrument whose quote currency matches the account base currency.

## Local dashboard snapshot

Export a sanitized account projection after creating or changing paper records:

```bash
atlas paper dashboard-export \
  --database .atlas/paper.sqlite \
  --account-id research-demo \
  --output .atlas/paper-dashboard.json
```

The export contains the base-currency portfolio snapshot, cash balances, marked positions, the latest 100 orders, gate-record state, fill count and audit-chain verification result. It does not include the SQLite database, account secrets, provider credentials or source market-data rows. Non-base currencies require explicit `--fx-rate CURRENCY=BASE_RATE` arguments.

The dashboard reads only this JSON projection through `GET /api/paper`. That route is disabled outside Next.js development mode and rejects non-local host/origin requests. Re-export the snapshot after ledger changes; the displayed generation time makes its age visible. This is a local development integration, not an authenticated production account API.

## Governance separation

The caller supplies a `TradeProposal` template. The runner changes only the side to match the calculated rebalance. It does not set or infer cash funding, ownership, possession, leverage, financing charges, FX settlement or Shariah review evidence.

A generated intent must still pass:
1. the existing fail-closed Shariah policy with current, instrument-specific approved review evidence; and
2. the independent risk engine with valid/fresh market data, cash, exposure, loss, drawdown, cooldown and halt checks.

The ledger refuses order acceptance without a persisted combined pre-trade approval. A strategy proposal is not an approval or execution instruction.

## Research boundary

The initial paper proposal runner accepts the existing `LongOnlyStrategy` interface. The current moving-average strategy is a transparent baseline. LightGBM remains a separate historical classification research workflow and is not wired to generate paper orders in V1.

The runner is not a market-impact model, broker fill simulator, or profitability claim. The next-bar paper simulator must separately define fill timing, costs, precision, incomplete candles and data-quality behaviour.
