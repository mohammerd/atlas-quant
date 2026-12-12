# Phase 1 market-data sources

Data availability does not imply permission to trade or Shariah compliance.

## Binance public spot
- Adapter: src/atlas_quant/data/binance_public.py
- Endpoint: https://data-api.binance.vision/api/v3/klines
- Public spot candles only; no account, user-data, order, margin, futures or withdrawal endpoint.
- Volume is base-asset traded volume. Prices and volume are venue-specific, not consolidated.
- References: https://github.com/binance/binance-spot-api-docs/blob/master/faqs/market_data_only.md and https://github.com/binance/binance-public-data

## Alpha Vantage
- Adapter: src/atlas_quant/data/alpha_vantage.py
- Requires ALPHAVANTAGE_API_KEY from the environment.
- TIME_SERIES_DAILY returns raw/unadjusted daily OHLCV in this adapter.
- FX_DAILY returns rates; volume is marked not_available.
- Verify quotas, entitlements, regional access, terms and commercial-use rights.
- Reference: https://www.alphavantage.co/documentation/

Preserve source files where permitted; record retrieval time, symbol, function, interval, parameters, source and adjustment mode. Do not redistribute provider data without a licence review.
