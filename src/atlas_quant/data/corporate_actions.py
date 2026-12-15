"""Typed, fail-closed contracts for equity corporate-action snapshots.

The feed is intentionally separate from raw OHLCV bars. These contracts do
not apply actions to the paper ledger or authorize research promotion.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256
import json
from typing import TypeAlias


CORPORATE_ACTION_SCHEMA_VERSION = "atlas.equity-corporate-actions.v1"
_SUPPORTED_ACTION_TYPES = {"stock_split", "cash_dividend"}


class CorporateActionCoverageStatus(StrEnum):
    """Provider-declared completeness of one instrument's action history."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


def _require_text(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty")


def _require_identifier(value: str, field_name: str) -> None:
    _require_text(value, field_name)
    if any(character.isspace() for character in value):
        raise ValueError(f"{field_name} must not contain whitespace")


def _require_date(value: date, field_name: str) -> None:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a date, not a datetime")


def _require_positive_decimal(value: Decimal, field_name: str) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must use Decimal; binary floats are not accepted")
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{field_name} must be finite and positive")


def _normalize_currency(value: str) -> str:
    _require_text(value, "currency")
    if value != value.upper() or len(value) != 3 or not value.isalpha():
        raise ValueError("currency must be a three-letter uppercase code")
    return value


def _normalize_retrieved_at(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("retrieved_at must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("retrieved_at must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class StockSplit:
    """A split ratio expressed as new shares received for each old share."""

    event_id: str
    instrument_id: str
    ex_date: date
    new_shares_per_old_share: Decimal
    source: str
    source_revision: str

    def __post_init__(self) -> None:
        _require_identifier(self.event_id, "event_id")
        _require_identifier(self.instrument_id, "instrument_id")
        _require_date(self.ex_date, "ex_date")
        _require_positive_decimal(self.new_shares_per_old_share, "new_shares_per_old_share")
        _require_text(self.source, "source")
        _require_text(self.source_revision, "source_revision")

    @property
    def action_type(self) -> str:
        return "stock_split"


@dataclass(frozen=True, slots=True)
class CashDividend:
    """A gross cash distribution per share, keyed to its ex-date."""

    event_id: str
    instrument_id: str
    ex_date: date
    payment_date: date
    gross_amount_per_share: Decimal
    currency: str
    source: str
    source_revision: str
    declaration_date: date | None = None
    record_date: date | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.event_id, "event_id")
        _require_identifier(self.instrument_id, "instrument_id")
        _require_date(self.ex_date, "ex_date")
        _require_date(self.payment_date, "payment_date")
        if self.payment_date < self.ex_date:
            raise ValueError("payment_date cannot be earlier than ex_date")
        _require_positive_decimal(self.gross_amount_per_share, "gross_amount_per_share")
        object.__setattr__(self, "currency", _normalize_currency(self.currency))
        _require_text(self.source, "source")
        _require_text(self.source_revision, "source_revision")
        if self.declaration_date is not None:
            _require_date(self.declaration_date, "declaration_date")
            if self.declaration_date > self.ex_date:
                raise ValueError("declaration_date cannot be later than ex_date")
        if self.record_date is not None:
            _require_date(self.record_date, "record_date")

    @property
    def action_type(self) -> str:
        return "cash_dividend"


@dataclass(frozen=True, slots=True)
class UnsupportedCorporateAction:
    """A known action that Atlas has not yet implemented accounting for."""

    event_id: str
    instrument_id: str
    action_type: str
    effective_date: date
    source: str
    source_revision: str

    def __post_init__(self) -> None:
        _require_identifier(self.event_id, "event_id")
        _require_identifier(self.instrument_id, "instrument_id")
        _require_text(self.action_type, "action_type")
        normalized_type = self.action_type.strip().casefold()
        if normalized_type in _SUPPORTED_ACTION_TYPES:
            raise ValueError("supported action types must use their typed event contract")
        object.__setattr__(self, "action_type", normalized_type)
        _require_date(self.effective_date, "effective_date")
        _require_text(self.source, "source")
        _require_text(self.source_revision, "source_revision")


CorporateActionEvent: TypeAlias = StockSplit | CashDividend | UnsupportedCorporateAction


@dataclass(frozen=True, slots=True)
class EquityCorporateActionSnapshot:
    """One provider snapshot of an instrument's corporate-action history.

    COMPLETE is a provider-declared coverage claim, not independent proof that
    the provider has supplied every action. The snapshot digest is deterministic
    and detects changes to the captured payload; it does not authenticate source.
    """

    instrument_id: str
    provider: str
    coverage_start: date
    coverage_end: date
    retrieved_at: datetime
    coverage_status: CorporateActionCoverageStatus
    events: tuple[CorporateActionEvent, ...]
    schema_version: str = CORPORATE_ACTION_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _require_identifier(self.instrument_id, "instrument_id")
        _require_text(self.provider, "provider")
        _require_date(self.coverage_start, "coverage_start")
        _require_date(self.coverage_end, "coverage_end")
        if self.coverage_end < self.coverage_start:
            raise ValueError("coverage_end cannot be earlier than coverage_start")
        object.__setattr__(self, "retrieved_at", _normalize_retrieved_at(self.retrieved_at))
        if not isinstance(self.coverage_status, CorporateActionCoverageStatus):
            raise TypeError("coverage_status must be a CorporateActionCoverageStatus")
        if not isinstance(self.events, tuple):
            raise TypeError("events must be an immutable tuple")
        if any(
            not isinstance(event, (StockSplit, CashDividend, UnsupportedCorporateAction))
            for event in self.events
        ):
            raise TypeError(
                "events must contain supported or explicitly unsupported action records"
            )
        if self.schema_version != CORPORATE_ACTION_SCHEMA_VERSION:
            raise ValueError("unsupported corporate-action schema version")

    @property
    def sha256(self) -> str:
        """Return a stable digest of this snapshot's canonical content."""
        serialized_events = [_event_payload(event) for event in self.events]
        serialized_events.sort(
            key=lambda item: (item["effective_date"], item["source"], item["event_id"])
        )
        payload = {
            "schema_version": self.schema_version,
            "instrument_id": self.instrument_id,
            "provider": self.provider,
            "coverage_start": self.coverage_start.isoformat(),
            "coverage_end": self.coverage_end.isoformat(),
            "retrieved_at": self.retrieved_at.isoformat().replace("+00:00", "Z"),
            "coverage_status": self.coverage_status.value,
            "events": serialized_events,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class CorporateActionIssue:
    code: str
    message: str
    event_id: str | None = None


@dataclass(frozen=True, slots=True)
class CorporateActionValidationReport:
    total_events: int
    supported_events: int
    unsupported_events: int
    issues: tuple[CorporateActionIssue, ...]

    @property
    def is_valid(self) -> bool:
        return not self.issues


def _event_payload(event: CorporateActionEvent) -> dict[str, str]:
    payload = {
        "event_id": event.event_id,
        "instrument_id": event.instrument_id,
        "source": event.source,
        "source_revision": event.source_revision,
    }
    if isinstance(event, StockSplit):
        return {
            **payload,
            "action_type": event.action_type,
            "effective_date": event.ex_date.isoformat(),
            "ratio": str(event.new_shares_per_old_share),
        }
    if isinstance(event, CashDividend):
        return {
            **payload,
            "action_type": event.action_type,
            "effective_date": event.ex_date.isoformat(),
            "payment_date": event.payment_date.isoformat(),
            "gross_amount_per_share": str(event.gross_amount_per_share),
            "currency": event.currency,
            "declaration_date": (
                event.declaration_date.isoformat() if event.declaration_date else ""
            ),
            "record_date": event.record_date.isoformat() if event.record_date else "",
        }
    return {
        **payload,
        "action_type": event.action_type,
        "effective_date": event.effective_date.isoformat(),
    }


def _effective_date(event: CorporateActionEvent) -> date:
    return event.effective_date if isinstance(event, UnsupportedCorporateAction) else event.ex_date


def validate_corporate_action_snapshot(
    snapshot: EquityCorporateActionSnapshot,
) -> CorporateActionValidationReport:
    """Validate action identities, coverage bounds and fail-closed event types."""
    if not isinstance(snapshot, EquityCorporateActionSnapshot):
        raise TypeError("snapshot must be an EquityCorporateActionSnapshot")

    issues: list[CorporateActionIssue] = []
    supported_events = 0
    unsupported_events = 0
    seen_ids: set[tuple[str, str]] = set()

    if snapshot.coverage_status is CorporateActionCoverageStatus.PARTIAL:
        issues.append(CorporateActionIssue(
            "corporate_action_coverage_partial",
            "provider reports incomplete corporate-action coverage",
        ))
    elif snapshot.coverage_status is CorporateActionCoverageStatus.UNKNOWN:
        issues.append(CorporateActionIssue(
            "corporate_action_coverage_unknown",
            "provider has not established corporate-action coverage completeness",
        ))

    for event in snapshot.events:
        if event.instrument_id != snapshot.instrument_id:
            issues.append(CorporateActionIssue(
                "corporate_action_instrument_mismatch",
                "event instrument does not match the snapshot instrument",
                event.event_id,
            ))
        event_date = _effective_date(event)
        if not snapshot.coverage_start <= event_date <= snapshot.coverage_end:
            issues.append(CorporateActionIssue(
                "corporate_action_outside_coverage",
                "event effective date falls outside the declared coverage interval",
                event.event_id,
            ))
        identity = (event.source, event.event_id)
        if identity in seen_ids:
            issues.append(CorporateActionIssue(
                "duplicate_corporate_action_id",
                "source event identifiers must be unique within a snapshot",
                event.event_id,
            ))
        seen_ids.add(identity)
        if isinstance(event, UnsupportedCorporateAction):
            unsupported_events += 1
            issues.append(CorporateActionIssue(
                "unsupported_corporate_action",
                f"Atlas has no accounting implementation for {event.action_type}",
                event.event_id,
            ))
        else:
            supported_events += 1

    return CorporateActionValidationReport(
        total_events=len(snapshot.events),
        supported_events=supported_events,
        unsupported_events=unsupported_events,
        issues=tuple(issues),
    )
