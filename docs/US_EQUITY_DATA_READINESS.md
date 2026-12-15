# US equity dataset readiness gate

The V1 readiness evaluator is implemented in `src/atlas_quant/data/readiness.py`:

`evaluate_us_daily_equity_readiness(...)`

It is a pre-research evidence gate for a single raw daily US common-stock dataset. It does not download data, modify prices, apply accounting entries, determine Shariah status, or authorize trades.

## Evidence required

The evaluator requires all of the following to match:

1. **Market bars:** one stable `XNAS:TICKER` or `XNYS:TICKER` instrument; equity asset class; daily bars; USD; traded share volume; raw unadjusted OHLCV.
2. **Instrument reference:** an explicit common-stock reference record, with a matching Nasdaq/NYSE identity, issuer, USD denomination, source and revision. ETFs, preferred shares and other security types are rejected.
3. **Manifest:** a valid Atlas dataset manifest, successfully checked against the actual local file with `verify_dataset_manifest`. It must match the bar identity, data source, row count, date range, daily/USD scope, raw adjustment mode and complete-action-coverage declaration.
4. **Data-rights approval:** a separate human-reviewed permission record bound to the exact manifest SHA-256 and provider. The approval must be active at evaluation time and explicitly allow private storage, internal research and derived analytics. Dashboard display and redistribution are not included by implication.
5. **Exchange calendar:** a versioned expected session-date schedule for the primary listing exchange. Every expected session in the dataset range must have a bar, and bars on non-session dates are blocked.
6. **Corporate actions:** a matching snapshot whose declared coverage spans the entire bar history. The existing event validator blocks partial/unknown coverage, duplicate source event identifiers, mismatched instruments and unsupported action types.

A passing report has a deliberately narrow scope: **internal US equity research only**. It does not mean the provider, licence, reference master, exchange calendar or coverage statement has been independently authenticated. The evaluator records and compares supplied evidence; it cannot verify external contracts or confirm that an external source is truthful.

## Example integration

The caller must first read the exact CSV and validate its manifest against that file. It must obtain the reference-master, calendar, corporate-action and rights-review records from their respective sources. The core call is then:

```python
verified_manifest = verify_dataset_manifest(csv_path)
report = evaluate_us_daily_equity_readiness(
    bars,
    verified_manifest,
    verified_manifest_sha256=verified_manifest.sha256,
    instrument_reference=instrument_reference,
    calendar_coverage=calendar_coverage,
    rights_approval=rights_approval,
    corporate_actions=corporate_action_snapshot,
    as_of=current_utc_time,
)
if not report.ready_for_internal_research:
    raise ValueError(report.blocking_reasons)
```

Pass `verified_manifest_sha256` only from the manifest returned by a successful `verify_dataset_manifest` call for the actual local CSV and sidecar. The digest must match the manifest supplied to the evaluator. Do not fabricate a rights review, instrument reference, calendar or corporate-action event feed for a real dataset. Synthetic fixtures are only for tests.

## Known boundaries

- The current Alpha Vantage adapter does not produce the canonical `XNAS:TICKER` / `XNYS:TICKER` instrument identity and does not supply split/dividend events. It therefore cannot pass this gate as-is.
- The exchange calendar is supplied as versioned evidence; this module does not independently generate NYSE/Nasdaq holidays, early closes or emergency closures.
- The reference contract identifies a security as a common stock but does not yet model full historical ticker changes, mergers, delistings or listing-history intervals. These must be covered by a point-in-time reference master before survivorship-safe historical universe research.
- The current evaluator is not wired into the strategy-promotion CLI. It is a separate domain gate pending a provider adapter and a real sample.
- Split and dividend effects are not yet posted to the paper ledger. Separate deterministic quantity, cost-basis, entitlement, cash-credit and audit reconciliation tests are required before paper-ledger sign-off.
- No dashboard endpoint, backend service, broker connector or live order path is introduced.

See [US equities V1 scope](US_EQUITIES_V1_SCOPE.md) and [pre-backend exit criteria](PRE_BACKEND_EXIT_CRITERIA.md).
