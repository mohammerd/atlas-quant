# Phase 1 market-data sources

Data availability does not imply permission to trade or Shariah compliance.

## Binance public spot
- Adapter: src/atlas_quant/data/binance_public.py
- Endpoint: https://data-api.binance.vision/api/v3/klines
- Public spot candles only; no account, user-data, order, margin, futures or withdrawal endpoint.
- The symbol is generic, not hard-coded to BTC; pairs such as `BTCUSDT` and `ETHUSDT` can be requested when they are listed on Binance spot and available from the public endpoint.
- Volume is base-asset traded volume. Prices and volume are venue-specific, not consolidated.
- References: https://github.com/binance/binance-spot-api-docs/blob/master/faqs/market_data_only.md and https://github.com/binance/binance-public-data

## CCXT public spot
- Adapter: src/atlas_quant/data/ccxt_public.py
- Optional dependency: install with `python -m pip install -e ".[crypto]"`.
- Uses public market metadata and native OHLCV methods only; no API key, account, order, margin, futures or withdrawal methods are accepted or called.
- Requires the selected market to be identified as spot and rejects emulated candles.
- The pair is generic, not hard-coded to BTC; pairs such as `BTC/USD` and `ETH/USD` can be requested when the selected CCXT exchange lists them as spot markets with native OHLCV support.
- These adapters create `AssetClass.CRYPTO` records; crypto is not treated as US equity. There is no curated or screened crypto universe yet.
- Crypto spot authorization is enabled in Atlas's default policy (`allow_crypto=True`) for cash-funded paper trading. A per-instrument adviser review is optional by default and can be required with `require_crypto_spot_review=True`. This is not a blanket religious ruling about every token or venue; no curated/screened crypto universe exists yet.
- Futures, forwards, options, perpetuals, CFDs, spread betting, short selling and other derivative or financing structures remain excluded by the transaction policy. Expanding beyond spot requires a separate qualified review and an explicit policy/code change.
- Review the exact exchange's data terms, quotas, market availability and redistribution rights before use.
- Reference: https://github.com/ccxt/ccxt

## Alpha Vantage
- Adapter: src/atlas_quant/data/alpha_vantage.py
- Requires ALPHAVANTAGE_API_KEY from the environment.
- TIME_SERIES_DAILY returns raw/unadjusted daily OHLCV in this adapter.
- FX_DAILY returns reference rates; volume is marked not_available. It does not expose bank-account currency balances, settlement, delivery, ownership or constructive possession.
- Atlas keeps FX trading disabled (`allow_fx=False`). A price feed is not a deliverable currency exchange and cannot itself satisfy the sarf checks. Even if FX is separately enabled, every proposal needs an exact spot sarf review, same-session settlement and verified possession; leverage, borrowing, swaps, CFDs, forwards and futures remain excluded.
- A future FX module would need a multi-currency ledger that records an actual debit of the sold currency and credit of the purchased currency, with evidence that the acquired balance is final and available to use. The current `same_session_settlement` and `fx_sarf_review_confirmed` fields are caller-supplied booleans, not authenticated bank or broker evidence. They are not enough to operate an FX bot. The current single-currency paper account does not implement that workflow.
- Verify quotas, entitlements, regional access, terms and commercial-use rights.
- Reference: https://www.alphavantage.co/documentation/

Provider fetch commands create a `.csv.manifest.json` sidecar with a SHA-256 checksum, UTC retrieval timestamp, endpoint, non-secret request parameters and adjustment/corporate-action metadata. The manifest defaults data rights to `unverified`; an accessible public endpoint does not grant redistribution or commercial-use rights. See [DATASET_MANIFESTS.md](DATASET_MANIFESTS.md).

The Alpha Vantage equity adapter currently uses raw, unadjusted daily OHLCV. Split and dividend adjustments are not included. Do not use this series for equity total-return or portfolio-performance conclusions across corporate actions. Review the provider's current adjusted-data offering and licensing before adopting another endpoint.
