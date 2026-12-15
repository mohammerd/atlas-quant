from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from atlas_quant.data.corporate_actions import (
    CashDividend,
    StockSplit,
    UnsupportedCorporateAction,
)
from atlas_quant.data.readiness_evidence import (
    US_EQUITY_READINESS_EVIDENCE_SCHEMA,
    parse_us_equity_readiness_evidence,
)


def _payload():
    return {
        "schema_version": US_EQUITY_READINESS_EVIDENCE_SCHEMA,
        "instrument_reference": {
            "instrument_id": "XNAS:AAPL",
            "issuer_name": "Apple Inc.",
            "security_type": "common_stock",
            "exchange": "XNAS",
            "currency": "USD",
            "source": "reference-provider",
            "source_revision": "2026-12-15",
            "retrieved_at": "2026-12-15T12:00:00Z",
        },
        "calendar_coverage": {
            "exchange": "XNAS",
            "coverage_start": "2024-01-01",
            "coverage_end": "2026-12-31",
            "session_dates": ["2025-01-02", "2025-01-03"],
            "source": "calendar-provider",
            "source_revision": "2026.12",
            "retrieved_at": "2026-12-15T12:00:00Z",
        },
        "rights_approval": {
            "provider": "market-data-provider",
            "dataset_sha256": "a" * 64,
            "reviewer": "Rights reviewer",
            "decision_reference": "terms-review-1",
            "permitted_uses": [
                "private_storage",
                "internal_research",
                "derived_analytics",
            ],
            "effective_at": "2026-12-01T00:00:00Z",
            "expires_at": "2027-01-01T00:00:00Z",
        },
        "corporate_actions": {
            "instrument_id": "XNAS:AAPL",
            "provider": "actions-provider",
            "coverage_start": "2024-01-01",
            "coverage_end": "2026-12-31",
            "retrieved_at": "2026-12-15T12:00:00Z",
            "coverage_status": "complete",
            "events": [],
        },
    }


def test_parse_readiness_evidence_bundle():
    evidence = parse_us_equity_readiness_evidence(_payload())
    assert evidence.instrument_reference.instrument_id == "XNAS:AAPL"
    assert evidence.instrument_reference.security_type == "common_stock"
    assert evidence.calendar_coverage.session_dates == (
        date(2025, 1, 2),
        date(2025, 1, 3),
    )
    assert evidence.rights_approval.dataset_sha256 == "a" * 64
    assert evidence.corporate_actions.events == ()


def test_parse_stock_split_and_cash_dividend_events():
    payload = _payload()
    payload["corporate_actions"]["events"] = [
        {
            "action_type": "stock_split",
            "event_id": "split-2020",
            "instrument_id": "XNAS:AAPL",
            "ex_date": "2025-01-02",
            "new_shares_per_old_share": "4",
            "source": "actions-provider",
            "source_revision": "v1",
        },
        {
            "action_type": "cash_dividend",
            "event_id": "dividend-2025",
            "instrument_id": "XNAS:AAPL",
            "ex_date": "2025-01-03",
            "payment_date": "2025-01-15",
            "gross_amount_per_share": "0.25",
            "currency": "USD",
            "source": "actions-provider",
            "source_revision": "v2",
            "declaration_date": "2024-12-20",
            "record_date": "2025-01-06",
        },
    ]
    evidence = parse_us_equity_readiness_evidence(payload)
    assert isinstance(evidence.corporate_actions.events[0], StockSplit)
    assert evidence.corporate_actions.events[0].new_shares_per_old_share == Decimal("4")
    assert isinstance(evidence.corporate_actions.events[1], CashDividend)
    assert evidence.corporate_actions.events[1].payment_date == date(2025, 1, 15)


def test_parse_unimplemented_action_as_explicit_unsupported_record():
    payload = _payload()
    payload["corporate_actions"]["events"] = [{
        "action_type": "spin_off",
        "event_id": "spinoff-1",
        "instrument_id": "XNAS:AAPL",
        "effective_date": "2025-01-02",
        "source": "actions-provider",
        "source_revision": "v1",
    }]
    evidence = parse_us_equity_readiness_evidence(payload)
    assert isinstance(evidence.corporate_actions.events[0], UnsupportedCorporateAction)
    assert evidence.corporate_actions.events[0].action_type == "spin_off"


def test_unknown_top_level_field_is_rejected():
    payload = _payload()
    payload["approved"] = True
    with pytest.raises(ValueError, match="fields mismatch"):
        parse_us_equity_readiness_evidence(payload)


def test_unsupported_schema_version_is_rejected():
    payload = _payload()
    payload["schema_version"] = "atlas.us-equity-readiness-evidence.v99"
    with pytest.raises(ValueError, match="unsupported readiness evidence schema"):
        parse_us_equity_readiness_evidence(payload)


def test_unknown_nested_fields_are_rejected():
    payload = _payload()
    payload["rights_approval"]["redistribution"] = True
    with pytest.raises(ValueError, match="rights_approval fields mismatch"):
        parse_us_equity_readiness_evidence(payload)


def test_naive_timestamp_is_rejected():
    payload = _payload()
    payload["instrument_reference"]["retrieved_at"] = "2026-12-15T12:00:00"
    with pytest.raises(ValueError, match="include a timezone"):
        parse_us_equity_readiness_evidence(payload)


def test_calendar_sessions_must_be_sorted_and_unique():
    payload = _payload()
    payload["calendar_coverage"]["session_dates"] = [
        "2025-01-03",
        "2025-01-02",
    ]
    with pytest.raises(ValueError, match="ascending order"):
        parse_us_equity_readiness_evidence(payload)


def test_binary_float_corporate_action_amount_is_rejected():
    payload = _payload()
    payload["corporate_actions"]["events"] = [{
        "action_type": "stock_split",
        "event_id": "split-2020",
        "instrument_id": "XNAS:AAPL",
        "ex_date": "2025-01-02",
        "new_shares_per_old_share": 4.0,
        "source": "actions-provider",
        "source_revision": "v1",
    }]
    with pytest.raises(ValueError, match="decimal string"):
        parse_us_equity_readiness_evidence(payload)
