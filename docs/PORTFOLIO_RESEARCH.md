# Multi-asset portfolio research

## Scope

`atlas research portfolio-backtest` is a fixed-weight, long-only historical benchmark across multiple instruments. It is separate from the existing single-instrument strategy backtester. The weights are supplied by the researcher or default to equal weights; Atlas does not optimize allocations or generate trading signals.

The command is research-only. It does not access broker accounts, place orders, or route trades. It does not apply or replace the separate Shariah review and paper-simulation gates.

## Inputs and alignment

Pass one canonical CSV or Atlas Parquet file for each instrument. The identifier before `=` must match the instrument identifier inside that dataset:

```bash
atlas research portfolio-backtest \
  --input SPY=datasets/spy.parquet \
  --input QQQ=datasets/qqq.csv \
  --weight SPY=0.60 \
  --weight QQQ=0.30 \
  --fee-bps 5 \
  --slippage-bps 5 \
  --periods-per-year 252
```

At least two instruments are required. Every input must contain at least three valid bars for one instrument, venue, timeframe and quote currency. All instruments in a portfolio must use the same quote currency and bar timeframe. Atlas does not perform FX conversion.

The engine intersects the UTC timestamps present in every input and uses only those exact shared timestamps. It never forward-fills, interpolates or invents missing prices. At least three shared timestamps are required. The run reports the number of observations per input and how many observations were excluded by the intersection.

This policy is intentionally conservative. Instruments with different exchange calendars or missing sessions may lose observations. Do not interpret the resulting time series as continuous market coverage.

## Allocation and execution model

When no `--weight` arguments are supplied, the engine assigns equal weights across all instruments. When weights are supplied, every input instrument must have exactly one weight. Each weight must be finite and between zero and one, and the total must not exceed one. Any remainder is held as cash. Short positions, leverage, borrowing and margin are not supported.

The target allocation is established before the replay and re-applied at every shared close. Returns from the previous shared close to the current shared close are earned using the weights held after the previous close. The portfolio is then rebalanced at the current close. Initial entry and each rebalance incur the configured combined fee and slippage rate on the gross absolute change in risky-asset weights. Cash earns zero.

This is an estimated close-to-close cost model, not an order-book, market-impact or broker-fill model. It does not model taxes, settlement, custody, distributions, corporate actions or currency conversion. Unadjusted equity data can materially distort historical performance. Verify adjustment coverage and data entitlements before relying on any result.

## Output and reproducibility

The report includes target weights, cash weight, shared timestamp coverage, per-input dropped observations, a deterministic equity-curve sample with first and last points preserved, period returns, annualized return and volatility, zero-hurdle Sharpe-like ratio, maximum drawdown, gross turnover, average exposure, rebalance count and estimated transaction costs. All headline metrics are calculated from the complete equity series; only the saved display curve is capped at 1,500 points, and sampled drawdowns retain the full-history high-water mark.

Each completed run is saved as a new `.atlas/runs/<run-id>.json` record using the `atlas.portfolio-experiment-run.v1` schema. It stores a separate SHA-256, file name, format, observation count, individual coverage range and provenance summary for every input, plus the code revision when the execution environment provides one. It does not embed raw source observations or local absolute file paths. Parquet-embedded source metadata remains a descriptive claim, not an authenticated provider attestation. Data rights default to unverified.

## Interpretation

The command is a transparent allocation benchmark, not a portfolio optimizer, recommendation, expected-return model or proof of profitability. Do not tune weights repeatedly against the same history and then treat the same period as independent confirmation. Preserve a locked holdout or a separate chronological evaluation plan for later strategy research.

A software workflow does not establish that an instrument or transaction is Shariah-compliant. Exact-instrument and transaction review remains a separate governance requirement. The portfolio benchmark does not make any asset eligible for the gated paper simulator.
