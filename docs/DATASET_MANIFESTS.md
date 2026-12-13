# Dataset provenance manifests — Data v0.5

Atlas writes a JSON sidecar beside each dataset downloaded through its read-only data commands:

`datasets/example.csv.manifest.json`

The manifest records the dataset file name and SHA-256 checksum, row count, instrument identity, bar range, source provider, base endpoint, non-secret request parameters, retrieval time, adjustment label, declared corporate-action coverage and data-rights status.

## Automatic manifests for provider downloads

The `atlas data fetch-binance`, `atlas data fetch-av-equity` and `atlas data fetch-av-fx` commands write the CSV and its manifest together. API keys, tokens, signatures and authorization values are not written to manifests. The Alpha Vantage request record stores the function, symbol or currency pair and output size, but never the API key.

The manifest defaults data rights to `unverified`. Public endpoint access does not establish rights to store, redistribute or commercially use market data. Review the provider's current licence, terms, account entitlements and regional restrictions separately.

## Existing local CSV files

Create a sidecar for a CSV already on disk:

```bash
atlas data create-manifest \
  --input datasets/my-equity.csv \
  --provider my-data-provider \
  --endpoint https://provider.example/api/history \
  --retrieved-at 2026-12-12T20:00:00Z \
  --request-parameter symbol=XYZ \
  --request-parameter interval=1d \
  --corporate-action-coverage not_assessed
```

Only provide `--retrieved-at` when the actual retrieval time is known. Omitting it records `null`; Atlas does not invent a retrieval timestamp. Do not include credentials or signed query URLs in the endpoint or request parameters.

Verify the dataset before research:

```bash
atlas data verify-manifest --input datasets/my-equity.csv
```

Research reports include manifest status and checksum details when a sidecar exists. A missing sidecar is reported as missing provenance. If a sidecar exists but the CSV has changed, the research command fails rather than silently using a different file.

## Parquet analytical snapshots

Install the optional storage and query dependencies with python -m pip install -e ".[data]".

The CLI can export a validated CSV snapshot to an Atlas Parquet file:

~~~bash
atlas data export-parquet --input datasets/my-equity.csv --output datasets/processed/my-equity.parquet
atlas data validate-parquet --input datasets/processed/my-equity.parquet
atlas data profile-parquet --input datasets/processed/my-equity.parquet
~~~

The Parquet schema is versioned and stores canonical OHLCV values as Arrow decimal columns, timestamps as UTC, and a SHA-256 checksum of the exact source CSV bytes. If the CSV has a manifest, export verifies it before writing and retains its checksum, provider name, data-rights status and verification state in file metadata. If no manifest exists, the file metadata records that provenance is missing. The exporter does not infer a retrieval time or alter the underlying rights status.

Use the --overwrite option only when intentionally replacing an existing local snapshot. Re-exporting a changed CSV produces a different Parquet checksum. Parquet metadata is not a signed provider attestation, a substitute for an independent data-rights review, or a replacement for the existing CSV manifest. Research backtesting, LightGBM training, walk-forward evaluation and gated paper simulation accept either CSV or Atlas Parquet input. Each research run records the exact input file format and SHA-256. For Parquet input, the embedded source-manifest status is retained as a claim, while the run's detached manifest status remains missing unless a separate Parquet manifest is introduced and verified.

## Corporate actions and adjustment limitations

The manifest records the adjustment label already present on the bars; it does not adjust prices or validate the provider's adjustment methodology. Corporate-action coverage defaults to `not_assessed` unless the caller supplies a more specific statement.

The current Alpha Vantage daily equity adapter requests raw `TIME_SERIES_DAILY` OHLCV and labels it `unadjusted`. Its generated manifest records that split/dividend adjustments are not included in those raw bars. Do not use those bars for equity return or portfolio-performance conclusions across splits and cash distributions. Obtain a correctly adjusted dataset or a complete corporate-action history and document the method before that analysis.

Binance and FX datasets are not treated as equity corporate-action-adjusted series. Their event and adjustment risks still require instrument-specific review.

## What a checksum does not prove

A SHA-256 match proves only that the current CSV bytes match the checksum stored in the sidecar. It does not authenticate who supplied the data, prove that a provider response was complete or correct, prove that the manifest itself is authentic, establish legal data rights, validate corporate actions, or establish Shariah permissibility. Manifests are provenance records, not signed attestations or audit certificates.
