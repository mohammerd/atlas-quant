# Phase 1 market-data sources

Data availability does not imply permission to trade, redistribute data or establish Shariah compliance.

## Binance public spot
- Adapter: src/atlas_quant/data/binance_public.py
- Paginated historical downloader: src/atlas_quant/data/binance_history.py
- Endpoint: https://data-api.binance.vision/api/v3/klines
- Public spot candles only; no account, user-data, order, margin, futures or withdrawal endpoint.
- The symbol is generic, not hard-coded to BTC; pairs such as BTCUSDT and ETHUSDT can be requested when listed on Binance Spot.
- Volume is base-asset traded volume. Prices and volume are venue-specific, not consolidated.
- The historical downloader requires an explicit timezone-aware start and exclusive end, pages forward by candle open timestamp, limits each request to 1,000 rows, rejects malformed/conflicting candles, and writes canonical data with a verified local manifest.
- Run it with python -m scripts.download_binance_spot_history. Output defaults to .atlas/datasets, which is git-ignored. Do not commit downloaded datasets or API responses.
- The manifest intentionally retains data_rights_status=unverified. A checksum proves byte consistency only; it does not prove provider identity, completeness or legal rights.
- Current Binance Public Data terms provide a narrow non-commercial/personal-trading exception for the owner's own account and require a separate written enterprise licence for other commercial use. The repository's MIT helper-code licence does not grant rights to the dataset.
- Review the current data terms before each new use: https://github.com/binance/binance-public-data/blob/master/TERMS_AND_CONDITIONS.md
- References: https://github.com/binance/binance-public-data and https://data.binance.vision/

## CCXT public spot
- Adapter: src/atlas_quant/data/ccxt_public.py
- Optional dependency: install with python -m pip install -e ".[crypto]".
- Uses public market metadata and native OHLCV methods only; no API key, account, order, margin, futures or withdrawal methods are accepted or called.
- Requires the selected market to be identified as spot and rejects emulated candles.
- The pair is generic, not hard-coded to BTC; pairs such as BTC/USD and ETH/USD can be requested when the selected CCXT exchange lists them as spot markets with native OHLCV support.
- These adapters create AssetClass.CRYPTO records; crypto is not treated as US equity. There is no curated or screened crypto universe yet.
- Crypto spot authorization is enabled in Atlas's default policy (allow_crypto=True) for cash-funded paper trading. A per-instrument adviser review is optional by default and can be required with require_crypto_spot_review=True. This is not a blanket religious ruling about every token or venue; no curated/screened crypto universe exists yet.
- Futures, forwards, options, perpetuals, CFDs, spread betting, short selling and other derivative or financing structures remain excluded by the transaction policy. Expanding beyond spot requires a separate qualified review and an explicit policy/code change.
- Review the exact exchange's data terms, quotas, market availability and redistribution rights before use.
- Reference: https://github.com/ccxt/ccxt

## Alpha Vantage
- Adapter: src/atlas_quant/data/alpha_vantage.py
- Requires ALPHAVANTAGE_API_KEY from the environment.
- TIME_SERIES_DAILY returns raw/unadjusted daily OHLCV in this adapter.
- FX_DAILY returns reference rates; volume is marked not_available. It does not expose bank-account currency balances, settlement, delivery, ownership or constructive possession.
- Atlas keeps FX trading disabled (allow_fx=False). A price feed is not a deliverable currency exchange and cannot itself satisfy the sarf checks. Even if FX is separately enabled, every proposal needs an exact spot sarf review, same-session settlement and verified possession; leverage, borrowing, swaps, CFDs, forwards and futures remain excluded.
- A future FX module would need a multi-currency ledger that records an actual debit of the sold currency and credit of the purchased currency, with evidence that the acquired balance is final and available to use. The current same_session_settlement and fx_sarf_review_confirmed fields are caller-supplied booleans, not authenticated bank or broker evidence. They are not enough to operate an FX bot. The current single-currency paper account does not implement that workflow.
- Verify quotas, entitlements, regional access, terms and commercial-use rights.
- Reference: https://www.alphavantage.co/documentation/

## US equities

US-listed common stocks on Nasdaq and NYSE remain the primary equity research scope. No provider has been approved for Atlas product use. The existing Alpha Vantage daily adapter is raw/unadjusted and does not provide the full corporate-action evidence required by the US-equity readiness evaluator. Do not promote it to equity research or live trading merely because it returns data. The provider evaluation, rights questions and evidence gates are documented in US_EQUITIES_V1_SCOPE.md and US_EQUITY_DATA_READINESS.md.

## Fundamental and macro supplements

- SEC EDGAR submissions and XBRL company facts are useful for filings and reported fundamentals, not daily OHLCV. API documentation: https://www.sec.gov/search-filings/edgar-application-programming-interfaces
- FRED can add macroeconomic series after review of the API terms and the restrictions attached to each underlying series: https://fred.stlouisfed.org/docs/api/terms_of_use.html
- Historical community datasets from Coin Metrics and individual GitHub/Kaggle repositories require an exact data licence and quality review. A repository's open-source code licence does not automatically license its market data.

Provider downloads create a .csv.manifest.json sidecar with a SHA-256 checksum, UTC retrieval timestamp, endpoint, non-secret request parameters and adjustment/corporate-action metadata. API keys, tokens and signatures must never be written into manifests or Git. A public endpoint is not proof of commercial-use rights.
