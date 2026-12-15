"""Strict JSON loading for the US-equity readiness evidence bundle.

The bundle contains claims and human-reviewed evidence. Parsing it does not
authenticate any provider, reviewer, listing source or exchange calendar.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from typing import Any

from atlas_quant.data.corporate_actions import (
    CashDividend,
    CorporateActionCoverageStatus,
    CorporateActionEvent,
    EquityCorporateActionSnapshot,
    StockSplit,
    UnsupportedCorporateAction,
)
from atlas_quant.data.readiness import (
    DataRightsApproval,
    USExchange,
    USListedCommonStockReference,
    USMarketCalendarCoverage,
)


US_EQUITY_READINESS_EVIDENCE_SCHEMA = "atlas.us-equity-readiness-evidence.v1"


@dataclass(frozen=True, slots=True)
class USDailyEquityReadinessEvidence:
    """Typed external evidence required by the US V1 readiness evaluator."""

    instrument_reference: USListedCommonStockReference
    calendar_coverage: USMarketCalendarCoverage
    rights_approval: DataRightsApproval
    corporate_actions: EquityCorporateActionSnapshot


def _object(value: Any, field_name: str, expected: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be a JSON object")
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise ValueError(
            f"{field_name} fields mismatch; missing={missing}, extra={extra}"
        )
    return value


def _text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _date(value: Any, field_name: str) -> date:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be an ISO date string")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO date string") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{field_name} must use YYYY-MM-DD format")
    return parsed


def _datetime(value: Any, field_name: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a timezone-aware ISO-8601 string")
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be a timezone-aware ISO-8601 string"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return parsed


def _decimal(value: Any, field_name: str) -> Decimal:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a decimal string")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"{field_name} must be a decimal string") from exc
    if not parsed.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return parsed


def _string_tuple(value: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a JSON array")
    return tuple(_text(item, field_name) for item in value)


def _parse_instrument_reference(value: Any) -> USListedCommonStockReference:
    fields = {
        "instrument_id", "issuer_name", "security_type", "exchange", "currency",
        "source", "source_revision", "retrieved_at",
    }
    record = _object(value, "instrument_reference", fields)
    try:
        exchange = USExchange(_text(record["exchange"], "instrument_reference.exchange"))
    except ValueError as exc:
        raise ValueError("instrument_reference.exchange must be XNAS or XNYS") from exc
    return USListedCommonStockReference(
        instrument_id=_text(record["instrument_id"], "instrument_reference.instrument_id"),
        issuer_name=_text(record["issuer_name"], "instrument_reference.issuer_name"),
        security_type=_text(record["security_type"], "instrument_reference.security_type"),
        exchange=exchange,
        currency=_text(record["currency"], "instrument_reference.currency"),
        source=_text(record["source"], "instrument_reference.source"),
        source_revision=_text(
            record["source_revision"], "instrument_reference.source_revision"
        ),
        retrieved_at=_datetime(
            record["retrieved_at"], "instrument_reference.retrieved_at"
        ),
    )


def _parse_calendar(value: Any) -> USMarketCalendarCoverage:
    fields = {
        "exchange", "coverage_start", "coverage_end", "session_dates",
        "source", "source_revision", "retrieved_at",
    }
    record = _object(value, "calendar_coverage", fields)
    try:
        exchange = USExchange(_text(record["exchange"], "calendar_coverage.exchange"))
    except ValueError as exc:
        raise ValueError("calendar_coverage.exchange must be XNAS or XNYS") from exc
    dates = record["session_dates"]
    if not isinstance(dates, list):
        raise ValueError("calendar_coverage.session_dates must be a JSON array")
    return USMarketCalendarCoverage(
        exchange=exchange,
        coverage_start=_date(record["coverage_start"], "calendar_coverage.coverage_start"),
        coverage_end=_date(record["coverage_end"], "calendar_coverage.coverage_end"),
        session_dates=tuple(
            _date(item, "calendar_coverage.session_dates[]") for item in dates
        ),
        source=_text(record["source"], "calendar_coverage.source"),
        source_revision=_text(
            record["source_revision"], "calendar_coverage.source_revision"
        ),
        retrieved_at=_datetime(
            record["retrieved_at"], "calendar_coverage.retrieved_at"
        ),
    )


def _parse_rights(value: Any) -> DataRightsApproval:
    fields = {
        "provider", "dataset_sha256", "reviewer", "decision_reference",
        "permitted_uses", "effective_at", "expires_at",
    }
    record = _object(value, "rights_approval", fields)
    return DataRightsApproval(
        provider=_text(record["provider"], "rights_approval.provider"),
        dataset_sha256=_text(
            record["dataset_sha256"], "rights_approval.dataset_sha256"
        ),
        reviewer=_text(record["reviewer"], "rights_approval.reviewer"),
        decision_reference=_text(
            record["decision_reference"], "rights_approval.decision_reference"
        ),
        permitted_uses=_string_tuple(
            record["permitted_uses"], "rights_approval.permitted_uses"
        ),
        effective_at=_datetime(record["effective_at"], "rights_approval.effective_at"),
        expires_at=_datetime(record["expires_at"], "rights_approval.expires_at"),
    )


def _parse_action(value: Any, index: int) -> CorporateActionEvent:
    field_name = f"corporate_actions.events[{index}]"
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be a JSON object")
    action_type = _text(value.get("action_type"), f"{field_name}.action_type").casefold()

    if action_type == "stock_split":
        record = _object(value, field_name, {
            "action_type", "event_id", "instrument_id", "ex_date",
            "new_shares_per_old_share", "source", "source_revision",
        })
        return StockSplit(
            event_id=_text(record["event_id"], f"{field_name}.event_id"),
            instrument_id=_text(
                record["instrument_id"], f"{field_name}.instrument_id"
            ),
            ex_date=_date(record["ex_date"], f"{field_name}.ex_date"),
            new_shares_per_old_share=_decimal(
                record["new_shares_per_old_share"],
                f"{field_name}.new_shares_per_old_share",
            ),
            source=_text(record["source"], f"{field_name}.source"),
            source_revision=_text(
                record["source_revision"], f"{field_name}.source_revision"
            ),
        )

    if action_type == "cash_dividend":
        record = _object(value, field_name, {
            "action_type", "event_id", "instrument_id", "ex_date",
            "payment_date", "gross_amount_per_share", "currency", "source",
            "source_revision", "declaration_date", "record_date",
        })
        return CashDividend(
            event_id=_text(record["event_id"], f"{field_name}.event_id"),
            instrument_id=_text(
                record["instrument_id"], f"{field_name}.instrument_id"
            ),
            ex_date=_date(record["ex_date"], f"{field_name}.ex_date"),
            payment_date=_date(record["payment_date"], f"{field_name}.payment_date"),
            gross_amount_per_share=_decimal(
                record["gross_amount_per_share"],
                f"{field_name}.gross_amount_per_share",
            ),
            currency=_text(record["currency"], f"{field_name}.currency"),
            source=_text(record["source"], f"{field_name}.source"),
            source_revision=_text(
                record["source_revision"], f"{field_name}.source_revision"
            ),
            declaration_date=(
                _date(record["declaration_date"], f"{field_name}.declaration_date")
                if record["declaration_date"] is not None else None
            ),
            record_date=(
                _date(record["record_date"], f"{field_name}.record_date")
                if record["record_date"] is not None else None
            ),
        )

    fields = {
        "action_type", "event_id", "instrument_id", "effective_date",
        "source", "source_revision",
    }
    record = _object(value, field_name, fields)
    return UnsupportedCorporateAction(
        event_id=_text(record["event_id"], f"{field_name}.event_id"),
        instrument_id=_text(record["instrument_id"], f"{field_name}.instrument_id"),
        action_type=action_type,
        effective_date=_date(
            record["effective_date"], f"{field_name}.effective_date"
        ),
        source=_text(record["source"], f"{field_name}.source"),
        source_revision=_text(
            record["source_revision"], f"{field_name}.source_revision"
        ),
    )


def _parse_corporate_actions(value: Any) -> EquityCorporateActionSnapshot:
    fields = {
        "instrument_id", "provider", "coverage_start", "coverage_end",
        "retrieved_at", "coverage_status", "events",
    }
    record = _object(value, "corporate_actions", fields)
    try:
        coverage_status = CorporateActionCoverageStatus(
            _text(record["coverage_status"], "corporate_actions.coverage_status")
        )
    except ValueError as exc:
        raise ValueError(
            "corporate_actions.coverage_status must be complete, partial or unknown"
        ) from exc
    events = record["events"]
    if not isinstance(events, list):
        raise ValueError("corporate_actions.events must be a JSON array")
    return EquityCorporateActionSnapshot(
        instrument_id=_text(
            record["instrument_id"], "corporate_actions.instrument_id"
        ),
        provider=_text(record["provider"], "corporate_actions.provider"),
        coverage_start=_date(
            record["coverage_start"], "corporate_actions.coverage_start"
        ),
        coverage_end=_date(
            record["coverage_end"], "corporate_actions.coverage_end"
        ),
        retrieved_at=_datetime(
            record["retrieved_at"], "corporate_actions.retrieved_at"
        ),
        coverage_status=coverage_status,
        events=tuple(_parse_action(event, index) for index, event in enumerate(events)),
    )


def parse_us_equity_readiness_evidence(
    payload: Any,
) -> USDailyEquityReadinessEvidence:
    """Parse a strict, versioned US-equity evidence JSON object."""
    record = _object(payload, "readiness_evidence", {
        "schema_version", "instrument_reference", "calendar_coverage",
        "rights_approval", "corporate_actions",
    })
    if record["schema_version"] != US_EQUITY_READINESS_EVIDENCE_SCHEMA:
        raise ValueError(
            f"unsupported readiness evidence schema: {record['schema_version']!r}"
        )
    return USDailyEquityReadinessEvidence(
        instrument_reference=_parse_instrument_reference(record["instrument_reference"]),
        calendar_coverage=_parse_calendar(record["calendar_coverage"]),
        rights_approval=_parse_rights(record["rights_approval"]),
        corporate_actions=_parse_corporate_actions(record["corporate_actions"]),
    )


def read_us_equity_readiness_evidence(
    path: str | Path,
) -> USDailyEquityReadinessEvidence:
    """Read and strictly validate one JSON readiness evidence bundle."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read US equity readiness evidence: {exc}") from exc
    return parse_us_equity_readiness_evidence(payload)
