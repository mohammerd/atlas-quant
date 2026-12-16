# Atlas strategy runner and research promotion

## Strategy-to-paper workflow

The V1 paper strategy runner connects the existing `LongOnlyStrategy` interface to the paper ledger and both independent pre-trade gates.

```text
Historical bars through close t
          |
Strategy proposes target weight
          |
Risk budget caps allocation and order notional
          |
OrderIntent (proposed at t)
          |
Shariah policy + independent risk evaluation
          |
Persist decision and order state
          |
If approved, simulated fill at close t+1
          |
SQLite cash / position / fill / audit ledger
```

The strategy receives only `bars[:index + 1]`. It cannot read future bars, the ledger, cash balances, risk decisions or Shariah review records. Its output is a target long/cash weight, not an executable order.

## Paper-run behaviour

- One instrument, asset class, venue, timeframe and quote currency per run.
- At least three strictly increasing, valid OHLCV bars are required.
- A requested weight is limited by the risk configuration's maximum instrument allocation and gross exposure.
- An order's notional is limited to the configured maximum per order. If the strategy requests a larger change, the runner may work toward the target through multiple subsequent orders.
- New intents are created after a bar closes; approved orders are filled using the next bar's close.
- Buy fills include upward slippage; sell fills include downward slippage. Fees are charged in the quote currency.
- No signal from the final bar is submitted because no later bar exists for its fill.
- Every order passes through the combined Shariah/risk gate and is recorded in the SQLite ledger before acceptance or rejection.
- US-equity CLI replay now requires a verified CSV manifest plus a passing versioned readiness bundle for instrument identity, trading-calendar coverage, data rights and complete corporate-action history. The replay applies split/dividend events on their ex-dates, restates pre-split strategy history into current share units, cancels an unfilled next-bar order when a split changes share units, and settles dividends on/after payment dates. It requires raw unadjusted traded-share bars. Direct low-level Python calls can still omit the optional snapshot and therefore do not receive this CLI readiness protection.
- Missing, unknown, conditional, disputed, expired or mismatched review evidence blocks any instrument for which a review is required, and any invalid review that is supplied. FX remains disabled. Cash-funded crypto spot is enabled by default without a per-token review; set `require_crypto_spot_review=True` to require one. Futures and other derivatives remain blocked.
- The runner creates a new account. Reusing an existing account is rejected to avoid mixing a new experiment with prior portfolio state.
- A fresh, single-currency local account is used; multi-currency portfolios and FX conversions are not part of this single-instrument runner.

## Example

The review below is illustrative. It is required for equities and for crypto only when `require_crypto_spot_review=True`; the default crypto spot policy can run without a per-token review record.

```python
from datetime import UTC, datetime
from decimal import Decimal

from atlas_quant.compliance.policy import ReviewStatus, ShariahReview
from atlas_quant.paper.ledger import PaperLedger
from atlas_quant.paper.strategy_runner import run_paper_strategy
from atlas_quant.research.strategies import MovingAverageTrend

now = datetime.now(UTC)
review = ShariahReview(
    instrument_id="EXACT-INSTRUMENT-ID",
    status=ReviewStatus.APPROVED,
    reviewer="Qualified reviewer name",
    methodology="Reviewed screening methodology and version",
    decision_reference="Adviser decision reference",
    reviewed_at=now,
    expires_at=now.replace(year=now.year + 1),
    transaction_scope="spot",
)

ledger = PaperLedger(".atlas/paper-ledger.sqlite3")
result = run_paper_strategy(
    bars,
    MovingAverageTrend(fast_window=20, slow_window=50),
    ledger,
    account_id="paper-run-2026-12-17-001",
    reviews={review.instrument_id: review},
)
print(result.total_return, result.max_drawdown, result.filled_order_count)
```

Do not copy the illustrative review values as real approval evidence.

## Research promotion gate

A historical result does not automatically become a paper strategy. The separate `evaluate_research_promotion` check requires:

- At least three disjoint walk-forward folds and at least 60 out-of-sample observations by default.
- A locked final holdout.
- A verified dataset manifest and reviewed data rights.
- Corporate-action coverage reviewed for the dataset.
- A passing instrument-specific dataset-readiness evaluation. For US equities,
  the caller should use the verified manifest and readiness evidence bundle;
  the promotion evidence boolean records that evaluated result and does not
  authenticate the underlying provider or reviewer claims.
- Fee and slippage stress tests.
- A benchmark comparison.
- A reproducible run.

The decision means only that the evidence package is complete enough to begin forward paper observation. It does not mean that the strategy is profitable, suitable, religiously permissible or ready for live execution. There is no live-execution promotion state.

## Known limitations

- This is a historical, one-instrument paper simulation, not a market-impact or broker-fill model.
- Fills use the next bar close. Intrabar order timing, spread, queue position, partial fills, market impact, exchange precision rules and taxes are not modelled.
- If a next-bar price gap makes a previously accepted buy unaffordable, the ledger rejects the fill and the simulation fails rather than inventing a fill.
- The pre-trade gate uses the information and portfolio snapshot at signal time. The runner does not represent a production real-time order-monitoring or execution service.
- The daily-loss circuit breaker resets at each UTC calendar-date boundary, using the previous bar's closing equity as the next session baseline. UTC date is a V1 approximation of an exchange trading session; venue-specific holiday and timezone calendars are not modelled.
- The strategy output is not a machine-learning prediction. The existing LightGBM classifier remains a research experiment and is not connected to paper orders.
- The runner does not establish a statistical edge. Use the existing leakage-aware walk-forward research and the separate promotion evidence gate before forward observation.

See `docs/PAPER_TRADING_CONTRACTS.md`, `docs/PAPER_LEDGER.md`, `docs/PAPER_RISK_AND_SHARIAH_GATES.md` and `docs/RESEARCH_PROTOCOL.md`.
