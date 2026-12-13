# Paper strategy proposal engine

## Purpose

`PaperStrategyRunner` converts a strategy's long/cash target allocation into one typed `OrderIntent`. It does not place an order, accept an order, call the ledger, or bypass either pre-trade gate.

The strategy is passed only a validated, immutable history ending at the signal bar. The intent timestamp and reference price come from that final bar. The runner requires the portfolio snapshot and any existing position mark to be consistent with the same final bar.

## Supported V1 scope

- One instrument, venue, timeframe and quote currency per proposal.
- Spot-only transaction proposals.
- Long/cash target weights from 0 to 1.
- Explicit strategy ID and version.
- Deterministic signal and intent IDs derived from the strategy version, portfolio snapshot and supplied historical bars.
- A configurable minimum notional threshold to avoid tiny rebalances.
- The instrument quote currency must equal the portfolio base currency. Multi-currency target-weight calculation requires a future explicit conversion-rate contract.

## Governance separation

The caller supplies a `TradeProposal` template. The runner changes only the side to match the calculated rebalance. It does not set or infer cash funding, ownership, possession, leverage, financing charges, FX settlement or Shariah review evidence.

A generated intent must still pass:
1. the existing fail-closed Shariah policy with current, instrument-specific approved review evidence; and
2. the independent risk engine with valid/fresh market data, cash, exposure, loss, drawdown, cooldown and halt checks.

The ledger refuses order acceptance without a persisted combined pre-trade approval. A strategy proposal is not an approval or execution instruction.

## Research boundary

The initial paper proposal runner accepts the existing `LongOnlyStrategy` interface. The current moving-average strategy is a transparent baseline. LightGBM remains a separate historical classification research workflow and is not wired to generate paper orders in V1.

The runner is not a market-impact model, broker fill simulator, or profitability claim. The next-bar paper simulator must separately define fill timing, costs, precision, incomplete candles and data-quality behaviour.
