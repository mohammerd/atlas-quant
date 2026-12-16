# Multi-market paper portfolio

## Status

Implemented as a Python API in `atlas_quant.paper.portfolio_runner`. This is a deterministic historical paper replay. It does not add broker connectivity, private exchange APIs, live order placement, custody or real fund movement.

## What it does

`run_multi_market_paper` accepts a mapping of instrument IDs to chronological `MarketBar` sequences and a matching mapping of long-only strategies. All strategies share one `PaperLedger` account, opening cash balances by quote currency, portfolio valuation, order-frequency limits, policy configuration and risk budget.

Each strategy sees only its own instrument's history through the current bar. A signal created after a bar can only fill at that instrument's next available bar close. For bars sharing a UTC timestamp, instrument IDs are processed in sorted order so reservation and risk outcomes are deterministic.

The runner currently supports the existing enabled equity and cash-funded crypto-spot policy paths. FX instruments are explicitly rejected. Derivatives, margin, leverage and short selling remain outside the supported transaction model.

## Multi-currency valuation

The account can hold separate opening cash balances in several quote currencies. Every non-base currency used by cash or input instruments requires an explicit positive rate in the `fx_rates` argument. These rates are used only to produce a base-currency portfolio snapshot and risk calculations. They are not fetched automatically, used as an executable FX quote, or treated as evidence of an exchange.

The ledger preserves cash and position values in their original currencies. Missing rates fail closed rather than silently converting or dropping values.

## Shared risk and cash reservations

Every proposed order passes the existing independent pre-trade policy and risk gates. The risk engine evaluates current portfolio exposure, available quote cash, instrument allocation, gross exposure, notional, market-data freshness, order frequency, daily loss, drawdown and manual halt state.

After an order passes both gates, a buy reserves the estimated quote-currency cash against its order ID. Reservations are deducted from available cash for subsequent proposals at the same timestamp. When a fill is applied, the reservation is consumed inside the same SQLite transaction as the fill and balance/position update; unused reservation is released at full fill. Cancellation releases the remaining reservation. Reservation state changes are included in the account hash-chained audit log.

The simulator uses the configured fee and slippage assumptions. The risk configuration's estimated fee allowance must cover the combined fee and slippage estimate. A price gap that makes a fill unaffordable after the reservation is consumed fails closed; it does not create cash or a synthetic partial fill.

The runner keeps at most one pending order per instrument. That prevents duplicate pending sell intents for the same position while allowing different instruments to be processed concurrently in the same replay timestamp. Sell quantities are checked against currently recorded holdings at fill time.

## Example

```python
from decimal import Decimal

from atlas_quant.paper import (
    MultiMarketPaperSimulationConfig,
    PaperLedger,
    run_multi_market_paper,
)
from atlas_quant.research.strategies import BuyAndHold

ledger = PaperLedger(".atlas/multi-market-paper.sqlite3")
config = MultiMarketPaperSimulationConfig(
    initial_cash_by_currency={
        "USD": Decimal("10000"),
        "USDT": Decimal("10000"),
    },
    base_currency="USD",
)

result = run_multi_market_paper(
    bars_by_instrument={
        "AAPL": aapl_bars,
        "ETH/USDT": eth_usdt_bars,
    },
    strategies={
        "AAPL": BuyAndHold(),
        "ETH/USDT": BuyAndHold(),
    },
    ledger=ledger,
    account_id="multi-market-demo",
    config=config,
    fx_rates={"USDT": Decimal("1")},
    reviews={"AAPL": current_aapl_review},
)
```

The example requires real, appropriately entitled bars, current review evidence for any instrument whose policy requires it, and a fresh account ID for each reproducible run. The `USDT` valuation rate is explicitly illustrative; production research must use a timestamped, source-documented valuation input.

## Current limitations

- The runner is a Python API, not yet a dedicated CLI workflow.
- The existing dashboard does not yet display multi-market run output or a live ledger view.
- It does not accept per-instrument corporate-action snapshots. For US-equity replay that requires complete verified split/dividend coverage, use the existing readiness-gated single-instrument CLI path.
- It does not model pending incoming/outgoing settlement balances, bank transfer lifecycle, or a two-leg FX exchange journal.
- FX settlement contracts remain structural only. A clean structural validation does not authenticate evidence or permit ledger posting.
- The portfolio is a paper simulation, not a brokerage account, investment recommendation or evidence of strategy profitability.
