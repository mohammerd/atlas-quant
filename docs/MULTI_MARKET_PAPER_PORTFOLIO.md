# Multi-market paper portfolio

## Status

Implemented as the Python API `atlas_quant.paper.portfolio_runner.run_multi_market_paper`. It is a deterministic historical paper replay. It does not add broker connectivity, private exchange APIs, live order placement, custody or real fund movement.

## What it does

The API accepts a mapping of instrument IDs to chronological `MarketBar` series and a matching strategy for every instrument. Each strategy sees only its own historical prefix. All strategies share one `PaperLedger` account, opening cash balances by quote currency, portfolio valuation, order-frequency limits, policy configuration and risk budget.

A signal created after a bar can only fill at that instrument's next available bar close. When multiple instruments have bars at the same UTC timestamp, they are processed in sorted instrument-ID order. This makes reservation and risk outcomes reproducible. Missing timestamps are not forward-filled; an instrument's most recent mark is retained, and stale existing positions block new orders when the configured freshness limit is exceeded.

## Supported markets and explicit boundaries

The runner uses the existing long-only, cash-funded policy and risk gates for supported equity and crypto spot proposals. Crypto spot remains enabled by the existing default policy. FX instruments are explicitly rejected by the multi-market runner. Derivatives, margin, leverage, borrowing and short selling remain excluded.

The runner does not yet accept per-instrument corporate-action snapshots. The existing readiness-gated US-equity single-instrument CLI remains the supported route for equity data that requires complete split/dividend coverage. Lower-level callers using the Python API are responsible for supplying correctly adjusted data and evidence appropriate to their instruments.

## Multi-currency valuation

An account can hold separate cash balances in multiple quote currencies. Every non-base currency used by opening cash or instrument bars requires an explicit positive rate in the `fx_rates` argument. These rates are used only for base-currency reporting and risk calculations. They are not fetched automatically, treated as executable FX quotes, or accepted as evidence of an exchange.

Currency codes follow the ledger's uppercase alphanumeric asset-code shape (2–12 characters), so crypto quote assets such as `USDT` can be represented. This format check is not a live ISO 4217 currency-registry lookup. Amounts remain denominated in their original currencies.

## Shared risk and reservations

Every proposed order passes the existing independent policy and portfolio risk gates. Risk includes order notional, available quote cash, instrument concentration, asset-class concentration, gross exposure, market-data freshness, daily loss, drawdown, order frequency, cooldown and manual halt.

After an order passes both gates, a buy reserves quote-currency cash against its order ID. The reservation reduces available cash for later proposals at the same timestamp. The reservation is consumed inside the same SQLite transaction as the fill and balance/position update. Cancellation or full fill releases any remaining amount. Reservation lifecycle events are recorded in the account hash chain.

In historical multi-market replay, a buy reservation uses the next bar's high as a conservative bound, plus the configured fee and slippage allowance. Strategy signals still see only the current historical prefix, and simulated fills still occur at the next bar's close; the future high is used only to size the local reservation, not to choose the signal or execution price. This is a historical-only reservation technique, not a live-order estimate. If the actual fill cost still exceeds its remaining reservation, the ledger rolls back the fill transaction. The simulator does not invent additional cash or force a fill.

The runner maintains at most one pending order per instrument, preventing overlapping buy/sell intents for the same position. Pending buys are counted in same-timestamp gross and asset-class exposure. A pending sell does not reduce projected exposure until it actually fills.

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

The example assumes a current exact-instrument review for equities. The USDT rate is illustrative only; research use should preserve the source and timestamp of every non-base valuation input. Each replay requires a fresh account ID.

## Current limitations

- The runner is a Python API and does not yet have a dedicated CLI command or dashboard result integration.
- Multi-market replay is historical and does not model queue position, partial execution probability or broker fills.
- Corporate-action-aware equity replay is not integrated into this API.
- Pending incoming/outgoing settlement balances and a two-leg FX settlement journal are not implemented.
- FX settlement evidence contracts validate structure only. A clean structural result does not authenticate evidence or permit ledger posting.
- The local SQLite audit hash chain is not tamper-proof external audit storage.
