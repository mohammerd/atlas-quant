from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.data.corporate_actions import (
    CorporateActionCoverageStatus,
    EquityCorporateActionSnapshot,
)
from atlas_quant.data.dataset_manifest import DatasetManifest, MANIFEST_SCHEMA
from atlas_quant.data.readiness import (
    DataRightsApproval,
    USExchange,
    USMarketCalendarCoverage,
    USListedCommonStockReference,
    evaluate_us_daily_equity_readiness,
)
from atlas_quant.models import AssetClass, MarketBar, VolumeType


AS_OF = datetime(2026, 12, 15, 12, tzinfo=UTC)
DATASET_SHA = "a" * 64


def _bars(*, instrument_id="XNAS:AAPL", currency="USD", adjustment="unadjusted",
          bar_dates=(date(2025, 1, 2), date(2025, 1, 3))):
    result = []
    for bar_date, price in zip(bar_dates, (Decimal("100"), Decimal("101")), strict=True):
        result.append(MarketBar(
            instrument_id=instrument_id,
            asset_class=AssetClass.EQUITY,
            venue="tiingo_eod",
            timestamp=datetime(bar_date.year, bar_date.month, bar_date.day, tzinfo=UTC),
            timeframe="1d",
            open=price,
            high=price + Decimal("1"),
            low=price - Decimal("1"),
            close=price,
            volume=Decimal("100000"),
            volume_unit="shares",
            currency=currency,
            volume_type=VolumeType.TRADED,
            source="tiingo_eod",
            adjustment=adjustment,
        ))
    return result


def _manifest(bars=None, *, sha=DATASET_SHA, provider="tiingo", coverage="complete"):
    values = bars if bars is not None else _bars()
    return DatasetManifest(
        schema_version=MANIFEST_SCHEMA,
        file_name="aapl.csv",
        sha256=sha,
        row_count=len(values),
        created_at="2026-12-15T12:00:00Z",
        retrieved_at="2026-12-15T11:00:00Z",
        provider=provider,
        endpoint="https://api.tiingo.com/tiingo/daily",
        request_parameters={"symbol": "AAPL"},
        instrument_id=values[0].instrument_id,
        asset_class=values[0].asset_class.value,
        venue=values[0].venue,
        timeframe=values[0].timeframe,
        currency=values[0].currency,
        source=values[0].source,
        start_timestamp=min(x.timestamp for x in values).isoformat().replace("+00:00", "Z"),
        end_timestamp=max(x.timestamp for x in values).isoformat().replace("+00:00", "Z"),
        adjustment_policy=values[0].adjustment,
        corporate_action_coverage=coverage,
        data_rights_status="unverified",
    )


def _instrument_reference(*, instrument_id="XNAS:AAPL"):
    return USListedCommonStockReference(
        instrument_id=instrument_id,
        issuer_name="Apple Inc.",
        security_type="common_stock",
        exchange=USExchange.NASDAQ,
        currency="USD",
        source="fixture-reference-master",
        source_revision="2026-12-15",
        retrieved_at=AS_OF,
    )


def _calendar(*, exchange=USExchange.NASDAQ, session_dates=None):
    return USMarketCalendarCoverage(
        exchange=exchange,
        coverage_start=date(2024, 1, 1),
        coverage_end=date(2026, 12, 31),
        session_dates=tuple(
            session_dates if session_dates is not None else (
                date(2025, 1, 2),
                date(2025, 1, 3),
                date(2025, 1, 6),
            )
        ),
        source="fixture-exchange-calendar",
        source_revision="2026.12",
        retrieved_at=AS_OF,
    )


def _rights(manifest=None, *, provider="tiingo", uses=None, expires=None):
    dataset = manifest if manifest is not None else _manifest()
    return DataRightsApproval(
        provider=provider,
        dataset_sha256=dataset.sha256,
        reviewer="Data rights reviewer",
        decision_reference="licence-review-2026-001",
        permitted_uses=tuple(uses if uses is not None else (
            "private_storage",
            "internal_research",
            "derived_analytics",
        )),
        effective_at=AS_OF - timedelta(days=1),
        expires_at=expires or AS_OF + timedelta(days=30),
    )


def _actions(*, instrument_id="XNAS:AAPL", coverage_start=date(2024, 1, 1),
             coverage_end=date(2026, 12, 31),
             status=CorporateActionCoverageStatus.COMPLETE):
    return EquityCorporateActionSnapshot(
        instrument_id=instrument_id,
        provider="fixture-actions-provider",
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        retrieved_at=AS_OF,
        coverage_status=status,
        events=(),
    )


def _evaluate(*, bars=None, manifest=None, verified_manifest_sha=DATASET_SHA,
              instrument_reference=None, calendar=None, rights=None, actions=None, as_of=AS_OF):
    values = bars if bars is not None else _bars()
    source_manifest = manifest if manifest is not None else _manifest(values)
    return evaluate_us_daily_equity_readiness(
        values,
        source_manifest,
        verified_manifest_sha256=verified_manifest_sha,
        instrument_reference=instrument_reference or _instrument_reference(
            instrument_id=values[0].instrument_id
        ),
        calendar_coverage=calendar if calendar is not None else _calendar(),
        rights_approval=rights if rights is not None else _rights(source_manifest),
        corporate_actions=actions if actions is not None else _actions(
            instrument_id=values[0].instrument_id
        ),
        as_of=as_of,
    )


def test_matching_us_common_stock_evidence_is_ready_for_internal_research():
    report = _evaluate()
    assert report.ready_for_internal_research
    assert report.blocking_reasons == ()
    assert report.instrument_id == "XNAS:AAPL"
    assert report.scope == "internal US equity research only"
    assert report.dataset_sha256 == DATASET_SHA
    assert report.corporate_action_sha256


def test_missing_manifest_blocks_readiness():
    report = evaluate_us_daily_equity_readiness(
        _bars(),
        None,
        verified_manifest_sha256=None,
        instrument_reference=_instrument_reference(),
        calendar_coverage=_calendar(),
        rights_approval=None,
        corporate_actions=None,
        as_of=AS_OF,
    )
    codes = {issue.code for issue in report.blocking_reasons}
    assert not report.ready_for_internal_research
    assert "dataset_manifest_missing" in codes
    assert "data_rights_approval_missing" in codes
    assert "corporate_action_snapshot_missing" in codes


def test_unverified_manifest_blocks_readiness():
    report = _evaluate(verified_manifest_sha=None)
    assert "dataset_manifest_not_verified" in {
        issue.code for issue in report.blocking_reasons
    }


def test_provider_rights_must_match_dataset_and_required_uses():
    manifest = _manifest()
    report = _evaluate(
        manifest=manifest,
        rights=_rights(manifest, provider="different-provider", uses=("private_storage",)),
    )
    codes = {issue.code for issue in report.blocking_reasons}
    assert "data_rights_provider_mismatch" in codes
    assert "required_internal_data_rights_missing" in codes


def test_provider_rights_must_bind_exact_dataset_checksum():
    manifest = _manifest()
    approval = _rights(manifest)
    wrong_digest = "b" * 64
    mismatched = DataRightsApproval(
        provider=approval.provider,
        dataset_sha256=wrong_digest,
        reviewer=approval.reviewer,
        decision_reference=approval.decision_reference,
        permitted_uses=approval.permitted_uses,
        effective_at=approval.effective_at,
        expires_at=approval.expires_at,
    )
    report = _evaluate(manifest=manifest, rights=mismatched)
    assert "data_rights_dataset_mismatch" in {
        issue.code for issue in report.blocking_reasons
    }


def test_expired_rights_approval_blocks_readiness():
    manifest = _manifest()
    approval = _rights(
        manifest,
        expires=AS_OF - timedelta(seconds=1),
    )
    report = _evaluate(manifest=manifest, rights=approval)
    assert "data_rights_approval_expired_or_not_yet_effective" in {
        issue.code for issue in report.blocking_reasons
    }


def test_unknown_or_partial_action_coverage_blocks_readiness():
    report = _evaluate(actions=_actions(status=CorporateActionCoverageStatus.PARTIAL))
    assert "corporate_action_coverage_partial" in {
        issue.code for issue in report.blocking_reasons
    }


def test_action_history_must_cover_entire_market_bar_history():
    report = _evaluate(actions=_actions(coverage_start=date(2025, 1, 3)))
    assert "corporate_action_history_starts_too_late" in {
        issue.code for issue in report.blocking_reasons
    }


def test_non_us_identifier_blocks_readiness_even_when_asset_class_is_equity():
    bars = _bars(instrument_id="AAPL")
    manifest = _manifest(bars)
    report = evaluate_us_daily_equity_readiness(
        bars,
        manifest,
        verified_manifest_sha256=manifest.sha256,
        instrument_reference=None,
        calendar_coverage=_calendar(),
        rights_approval=_rights(manifest),
        corporate_actions=_actions(instrument_id="AAPL"),
        as_of=AS_OF,
    )
    assert "non_us_primary_listing_identity" in {
        issue.code for issue in report.blocking_reasons
    }


def test_non_usd_or_adjusted_bars_block_raw_research_readiness():
    currency_report = _evaluate(bars=_bars(currency="EUR"))
    adjusted_report = _evaluate(bars=_bars(adjustment="total_return_adjusted"))
    assert "non_usd_quote_currency" in {
        issue.code for issue in currency_report.blocking_reasons
    }
    assert "raw_price_series_required" in {
        issue.code for issue in adjusted_report.blocking_reasons
    }


def test_instrument_reference_is_required_and_must_match_exchange_identity():
    with pytest.raises(ValueError, match="instrument exchange"):
        USListedCommonStockReference(
            instrument_id="XNAS:AAPL",
            issuer_name="Apple Inc.",
            security_type="common_stock",
            exchange=USExchange.NYSE,
            currency="USD",
            source="fixture-reference-master",
            source_revision="v1",
            retrieved_at=AS_OF,
        )
    report = evaluate_us_daily_equity_readiness(
        _bars(),
        _manifest(),
        verified_manifest_sha256=DATASET_SHA,
        instrument_reference=None,
        calendar_coverage=_calendar(),
        rights_approval=_rights(),
        corporate_actions=_actions(),
        as_of=AS_OF,
    )
    assert "instrument_reference_missing" in {
        issue.code for issue in report.blocking_reasons
    }


def test_non_common_stock_reference_is_rejected():
    with pytest.raises(ValueError, match="common_stock"):
        USListedCommonStockReference(
            instrument_id="XNAS:SPY",
            issuer_name="SPDR S&P 500 ETF Trust",
            security_type="etf",
            exchange=USExchange.NASDAQ,
            currency="USD",
            source="fixture-reference-master",
            source_revision="v1",
            retrieved_at=AS_OF,
        )



def test_missing_exchange_calendar_blocks_readiness():
    report = evaluate_us_daily_equity_readiness(
        _bars(),
        _manifest(),
        verified_manifest_sha256=DATASET_SHA,
        instrument_reference=_instrument_reference(),
        calendar_coverage=None,
        rights_approval=_rights(),
        corporate_actions=_actions(),
        as_of=AS_OF,
    )
    assert "market_calendar_coverage_missing" in {
        issue.code for issue in report.blocking_reasons
    }


def test_missing_expected_exchange_session_blocks_readiness():
    bars = _bars(bar_dates=(date(2025, 1, 2), date(2025, 1, 6)))
    report = _evaluate(bars=bars)
    assert "market_data_sessions_missing" in {
        issue.code for issue in report.blocking_reasons
    }


def test_calendar_must_match_primary_listing_exchange():
    report = _evaluate(calendar=_calendar(exchange=USExchange.NYSE))
    assert "market_calendar_exchange_mismatch" in {
        issue.code for issue in report.blocking_reasons
    }


def test_verified_manifest_digest_must_match_exact_manifest():
    report = _evaluate(verified_manifest_sha="b" * 64)
    assert "dataset_manifest_not_verified" in {
        issue.code for issue in report.blocking_reasons
    }
