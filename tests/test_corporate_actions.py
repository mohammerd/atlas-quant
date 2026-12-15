from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from atlas_quant.data.corporate_actions import (
    CashDividend,
    CorporateActionCoverageStatus,
    EquityCorporateActionSnapshot,
    StockSplit,
    UnsupportedCorporateAction,
    validate_corporate_action_snapshot,
)


def _snapshot(events=(), *, status=CorporateActionCoverageStatus.COMPLETE):
    return EquityCorporateActionSnapshot(
        instrument_id="XNAS:AAPL",
        provider="fixture-provider",
        coverage_start=date(2024, 1, 1),
        coverage_end=date(2026, 12, 31),
        retrieved_at=datetime(2026, 12, 15, 12, tzinfo=UTC),
        coverage_status=status,
        events=tuple(events),
    )


def test_stock_split_uses_new_shares_per_old_share_ratio():
    event = StockSplit(
        event_id="split-2020-08",
        instrument_id="XNAS:AAPL",
        ex_date=date(2020, 8, 31),
        new_shares_per_old_share=Decimal("4"),
        source="fixture-provider",
        source_revision="v1",
    )
    assert event.action_type == "stock_split"
    assert event.new_shares_per_old_share == Decimal("4")


def test_stock_split_rejects_float_ratio():
    with pytest.raises(TypeError, match="Decimal"):
        StockSplit(
            event_id="split-1",
            instrument_id="XNAS:AAPL",
            ex_date=date(2020, 8, 31),
            new_shares_per_old_share=4.0,  # type: ignore[arg-type]
            source="fixture-provider",
            source_revision="v1",
        )


def test_cash_dividend_captures_ex_and_payment_dates_separately():
    event = CashDividend(
        event_id="dividend-1",
        instrument_id="XNAS:AAPL",
        ex_date=date(2026, 2, 6),
        payment_date=date(2026, 2, 12),
        gross_amount_per_share=Decimal("0.26"),
        currency="USD",
        source="fixture-provider",
        source_revision="v2",
        declaration_date=date(2026, 1, 29),
        record_date=date(2026, 2, 9),
    )
    assert event.action_type == "cash_dividend"
    assert event.ex_date < event.payment_date
    assert event.currency == "USD"


def test_cash_dividend_rejects_payment_before_ex_date():
    with pytest.raises(ValueError, match="payment_date"):
        CashDividend(
            event_id="dividend-1",
            instrument_id="XNAS:AAPL",
            ex_date=date(2026, 2, 6),
            payment_date=date(2026, 2, 5),
            gross_amount_per_share=Decimal("0.26"),
            currency="USD",
            source="fixture-provider",
            source_revision="v1",
        )


def test_complete_snapshot_with_no_events_is_structurally_valid():
    report = validate_corporate_action_snapshot(_snapshot())
    assert report.is_valid
    assert report.total_events == 0


def test_partial_or_unknown_coverage_blocks_validation():
    partial = validate_corporate_action_snapshot(
        _snapshot(status=CorporateActionCoverageStatus.PARTIAL)
    )
    unknown = validate_corporate_action_snapshot(
        _snapshot(status=CorporateActionCoverageStatus.UNKNOWN)
    )
    assert not partial.is_valid
    assert "corporate_action_coverage_partial" in {issue.code for issue in partial.issues}
    assert not unknown.is_valid
    assert "corporate_action_coverage_unknown" in {issue.code for issue in unknown.issues}


def test_unsupported_action_fails_closed():
    event = UnsupportedCorporateAction(
        event_id="rights-issue-1",
        instrument_id="XNAS:AAPL",
        action_type="rights_issue",
        effective_date=date(2026, 3, 1),
        source="fixture-provider",
        source_revision="v1",
    )
    report = validate_corporate_action_snapshot(_snapshot((event,)))
    assert not report.is_valid
    assert report.unsupported_events == 1
    assert "unsupported_corporate_action" in {issue.code for issue in report.issues}


def test_snapshot_rejects_events_for_another_instrument():
    event = StockSplit(
        event_id="split-1",
        instrument_id="XNAS:MSFT",
        ex_date=date(2025, 1, 1),
        new_shares_per_old_share=Decimal("2"),
        source="fixture-provider",
        source_revision="v1",
    )
    report = validate_corporate_action_snapshot(_snapshot((event,)))
    assert "corporate_action_instrument_mismatch" in {issue.code for issue in report.issues}


def test_snapshot_rejects_events_outside_coverage_range():
    event = StockSplit(
        event_id="split-1",
        instrument_id="XNAS:AAPL",
        ex_date=date(2023, 1, 1),
        new_shares_per_old_share=Decimal("2"),
        source="fixture-provider",
        source_revision="v1",
    )
    report = validate_corporate_action_snapshot(_snapshot((event,)))
    assert "corporate_action_outside_coverage" in {issue.code for issue in report.issues}


def test_duplicate_event_ids_from_same_source_block_snapshot():
    first = StockSplit(
        event_id="split-1",
        instrument_id="XNAS:AAPL",
        ex_date=date(2025, 1, 1),
        new_shares_per_old_share=Decimal("2"),
        source="fixture-provider",
        source_revision="v1",
    )
    second = StockSplit(
        event_id="split-1",
        instrument_id="XNAS:AAPL",
        ex_date=date(2025, 1, 1),
        new_shares_per_old_share=Decimal("2"),
        source="fixture-provider",
        source_revision="v2",
    )
    report = validate_corporate_action_snapshot(_snapshot((first, second)))
    assert "duplicate_corporate_action_id" in {issue.code for issue in report.issues}


def test_snapshot_digest_is_order_independent_but_revision_sensitive():
    first = StockSplit(
        event_id="split-1",
        instrument_id="XNAS:AAPL",
        ex_date=date(2025, 1, 1),
        new_shares_per_old_share=Decimal("2"),
        source="fixture-provider",
        source_revision="v1",
    )
    second = CashDividend(
        event_id="div-1",
        instrument_id="XNAS:AAPL",
        ex_date=date(2025, 2, 1),
        payment_date=date(2025, 2, 15),
        gross_amount_per_share=Decimal("0.25"),
        currency="USD",
        source="fixture-provider",
        source_revision="v1",
    )
    assert _snapshot((first, second)).sha256 == _snapshot((second, first)).sha256
    changed = StockSplit(
        event_id="split-1",
        instrument_id="XNAS:AAPL",
        ex_date=date(2025, 1, 1),
        new_shares_per_old_share=Decimal("2"),
        source="fixture-provider",
        source_revision="v2",
    )
    assert _snapshot((changed, second)).sha256 != _snapshot((first, second)).sha256
