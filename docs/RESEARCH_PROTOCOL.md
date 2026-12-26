# Atlas quantitative research protocol — v0.1

## Purpose
Establish whether a strategy contains a reproducible statistical edge after realistic estimated costs. A backtest is a research result, not a forecast, investment recommendation, or evidence of Shariah permissibility.

## Execution contract
- Strategy signals are calculated after each bar using only the historical prefix available at that timestamp.
- A signal formed at close t is applied at the next bar close, t+1.
- The return from close t to close t+1 is earned using the position held immediately after close t.
- Initial positions, turnover, fees and slippage are explicit configuration inputs.
- The prototype supports long/cash target weights only, in [0, 1]. No shorts, leverage, borrowing, margin or derivatives.
- The prototype is a daily-bar approximation, not a market-impact model or broker fill simulator. It does not model intraday execution, queue position, partial fills, taxes, custody, FX conversion or corporate actions.

## Required research controls
1. Validate the dataset; use one instrument, venue, timeframe and currency per run.
2. Verify the dataset manifest before analysis; retain the CSV checksum, provider, retrieval date, request parameters and data-rights review notes.
3. Preserve raw/adjusted status and corporate-action coverage. Do not use unadjusted equity OHLCV for return/performance conclusions across splits and cash distributions.
4. Use chronological splits. Never random-shuffle time-series observations.
5. Use walk-forward validation and keep a final holdout period untouched until strategy selection is complete.
6. Calculate features from information available at the decision timestamp; shift labels and positions correctly.
7. Include plausible fees and slippage, then stress-test higher costs.
8. Compare with buy-and-hold and cash/no-position baselines.
9. Report total and annualized return, volatility, zero-hurdle Sharpe-like ratio, drawdown, turnover, exposure, rebalance count and costs.
10. Record dataset version, code commit, parameters, random seeds and evaluation window.
11. Report negative results, failed experiments and uncertainty; avoid selecting the best run from a large search without multiple-testing controls.

## Binance Spot history completeness

The date-bounded downloader records its inclusive start and exclusive end in the verified CSV manifest. Before using a downloaded fixed-interval Binance Spot series, run:

```bash
atlas data check-binance-history --input .atlas/datasets/BTCUSDT-1d.csv
```

The command verifies the CSV checksum and canonical data, compares every expected interval open time with the actual series, and blocks missing, out-of-range or unfinished candles. The first implementation supports fixed-duration Binance intervals such as minutes, hours and days; calendar-month and weekly interval inference is deliberately unsupported. Its result is technical integrity evidence only. It does not authenticate Binance, establish data rights, or approve an instrument for trading. Equity gap detection remains dependent on a versioned exchange calendar.

## Multi-asset fixed-weight portfolio benchmark

- Use one validated dataset per exact instrument identifier. Each input must represent one instrument, venue, timeframe and quote currency.
- Require a common quote currency and bar timeframe across all instruments. No implicit FX conversion is permitted.
- Align inputs only on exact shared UTC timestamps. Do not forward-fill, interpolate, or synthesize missing bars. Record excluded observations per instrument.
- Declare long-only target weights before replay. Weights must cover each instrument exactly, remain between zero and one, and sum to no more than one. Residual capital remains as zero-yield cash.
- Apply returns from one shared close to the next using weights held immediately after the prior close, then rebalance at the current shared close. Include initial entry, turnover, fees and slippage in the cost assumptions.
- Report the exact input checksum and provenance independently for every dataset. A valid checksum does not verify market-data rights, provider authenticity, corporate-action treatment or Shariah eligibility.
- The current fixed-weight benchmark is not a weight optimizer, a model-generated strategy, or an investment recommendation. Preserve a locked chronological evaluation period before making any strategy-selection claims.
- The benchmark does not model FX conversion, distributions, taxes, settlement, custody, market impact, partial fills or broker execution. Treat cost assumptions as estimates and stress-test them.

## Predictive modelling protocol
- Define targets explicitly. The first classifier predicts whether the next bar's close is above the decision bar's close; it does not predict a tradable return or issue a transaction instruction.
- Construct features from bars available at the feature timestamp only. Store each label's ending timestamp separately.
- Use chronological train/validation/test partitions. Purge training labels that reach or cross the validation boundary, and validation labels that reach or cross the test boundary.
- Fit model parameters and select iterations using training and validation data only. Evaluate once on the untouched final test partition.
- Compare against a training-period majority-class probability baseline. Report log loss, Brier score, accuracy and class/prediction rates; do not report only accuracy.
- Fix random seeds and use deterministic CPU settings where supported. Record model/library version, data source, adjustment policy, period, parameters and code commit.
- Do not infer investment returns, trade profitability or Shariah status from classification metrics or feature importance.
- Synthetic fixtures are for software testing only. They are not evidence of predictive skill and must never be used to claim an edge.

## Expanding-window walk-forward evaluation

- Use the same chronological feature and label contract as the single-split experiment. Never shuffle observations.
- Start with an initial training window, a later validation window, and a still later test window. Expand training as time advances while keeping validation and test window lengths fixed.
- Purge training labels that reach or cross the validation boundary and validation labels that reach or cross the test boundary.
- Keep test windows consecutive and non-overlapping. Purge test labels that reach the next test window so multi-bar label horizons cannot overlap adjacent out-of-sample evaluation periods.
- Fit each fold independently. Select boosting iterations using only that fold's validation data; do not inspect its test data before prediction.
- Report pooled out-of-sample metrics as well as per-fold metrics and dispersion. Compare against a baseline estimated from that fold's training labels.
- Walk-forward test periods can later become historical training/validation data in subsequent folds. Do not repeatedly tune against the same folds and describe them as independent confirmation; keep a separate final locked holdout for the final model assessment.
- The walk-forward classifier remains a research diagnostic. It does not estimate investable returns, model execution costs, construct a portfolio, or bypass Shariah review.

## Metric interpretation
- The zero-hurdle Sharpe-like statistic uses a zero arithmetic hurdle. It does not assume an interest-bearing risk-free rate and should not be described as a financing return.
- Annualization periods must match the instrument's actual calendar/trading schedule (e.g. 252 for typical equity/FX sessions; crypto spot often uses 365 daily periods). Atlas CLI defaults to 252 for equity/FX and 365 for crypto daily bars, but the caller must verify the chosen calendar.
- Fee/slippage defaults are illustrative placeholders. Replace them with venue/broker-specific estimates and stress-test them before drawing conclusions.
- A high backtest return is not proof of future profitability. Out-of-sample and paper-trading evidence are required.

## Shariah boundary
Backtesting market data does not make an instrument tradable or halal. FX transaction authorization remains disabled. Cash-funded crypto spot is enabled in Atlas's policy (`allow_crypto=True`) and can enter the paper strategy runner without mandatory per-token review by default; `require_crypto_spot_review=True` can enforce current, approved evidence for the exact instrument and spot scope. Cash funding, leverage, interest, ownership and possession checks remain in force. Futures and other derivative structures remain excluded. Equity eligibility requires adviser-approved methodology and instrument-specific evidence. The backtest engine does not bypass or replace the separate governance and risk gates.
