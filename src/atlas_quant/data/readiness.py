"""Fail-closed readiness evaluation for US-listed daily-equity datasets.

This module evaluates evidence; it does not authenticate a reviewer, provider,
licence, or completeness claim. Human and provider evidence must be obtained
outside Atlas and bound to the exact immutable dataset snapshot.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
import re

from atlas_quant.data.corporate_actions import (
    EquityCorporateActionSnapshot,
    validate_corporate_action_snapshot,
)
from atlas_quant.data.dataset_manifest import DatasetManifest
from atlas_quant.data.validation import validate_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType


_REQUIRED_INTERNAL_USES = frozenset({
    "private_storage",
    "internal_research",
    "derived_analytics",
})
_US_INSTRUMENT_PATTERN = re.compile(r"^(?:XNAS|XNYS):[A-Z0-9][A-Z0-9.-]{0,14}$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def _normalize_utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


class USExchange(StrEnum):
    NASDAQ = "XNAS"
    NYSE = "XNYS"


@dataclass(frozen=True, slots=True)
class USListedCommonStockReference:
    """Reference-master claim for an eligible Nasdaq/NYSE common stock.

    A reference record is required because an equity asset class alone does
    not distinguish common stock from ETFs, preferred shares or other products.
    """

    instrument_id: str
    issuer_name: str
    security_type: str
    exchange: USExchange
    currency: str
    source: str
    source_revision: str
    retrieved_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, str) or not _US_INSTRUMENT_PATTERN.fullmatch(
            self.instrument_id
        ):
            raise ValueError("instrument_id must use XNAS:TICKER or XNYS:TICKER identity")
        if not isinstance(self.issuer_name, str) or not self.issuer_name.strip():
            raise ValueError("issuer_name must not be empty")
        if self.security_type != "common_stock":
            raise ValueError("US V1 supports common_stock securities only")
        if not isinstance(self.exchange, USExchange):
            raise TypeError("exchange must be a USExchange")
        if self.instrument_id.split(":", maxsplit=1)[0] != self.exchange.value:
            raise ValueError("instrument exchange must match its qualified identifier")
        if self.currency != "USD":
            raise ValueError("US V1 common-stock reference currency must be USD")
        for field_name in ("source", "source_revision"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must not be empty")
        object.__setattr__(
            self, "retrieved_at", _normalize_utc(self.retrieved_at, "retrieved_at")
        )


@dataclass(frozen=True, slots=True)
class USMarketCalendarCoverage:
    """Versioned expected daily trading sessions for one US exchange."""

    exchange: USExchange
    coverage_start: date
    coverage_end: date
    session_dates: tuple[date, ...]
    source: str
    source_revision: str
    retrieved_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.exchange, USExchange):
            raise TypeError("exchange must be a USExchange")
        for field_name in ("coverage_start", "coverage_end"):
            value = getattr(self, field_name)
            if not isinstance(value, date) or isinstance(value, datetime):
                raise TypeError(f"{field_name} must be a date")
        if self.coverage_end < self.coverage_start:
            raise ValueError("calendar coverage_end cannot be earlier than coverage_start")
        if not isinstance(self.session_dates, tuple):
            raise TypeError("session_dates must be an immutable tuple")
        if any(
            not isinstance(session, date) or isinstance(session, datetime)
            for session in self.session_dates
        ):
            raise TypeError("session_dates must contain dates")
        if tuple(sorted(set(self.session_dates))) != self.session_dates:
            raise ValueError("session_dates must be unique and in ascending order")
        if any(
            not self.coverage_start <= session <= self.coverage_end
            for session in self.session_dates
        ):
            raise ValueError("session date falls outside declared calendar coverage")
        for field_name in ("source", "source_revision"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must not be empty")
        object.__setattr__(
            self, "retrieved_at", _normalize_utc(self.retrieved_at, "retrieved_at")
        )


@dataclass(frozen=True, slots=True)
class DataRightsApproval:
    """Human-reviewed permissions for one exact provider dataset snapshot.

    This is an evidence record, not a legal opinion or provider authentication.
    Dashboard display and redistribution are intentionally separate permissions.
    """

    provider: str
    dataset_sha256: str
    reviewer: str
    decision_reference: str
    permitted_uses: tuple[str, ...]
    effective_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        for field_name in ("provider", "reviewer", "decision_reference"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must not be empty")
        if not isinstance(self.dataset_sha256, str) or not _SHA256_PATTERN.fullmatch(
            self.dataset_sha256
        ):
            raise ValueError("dataset_sha256 must be a lowercase SHA-256 digest")
        if not isinstance(self.permitted_uses, tuple):
            raise TypeError("permitted_uses must be an immutable tuple")
        if any(not isinstance(use, str) or not use.strip() for use in self.permitted_uses):
            raise ValueError("permitted_uses must contain non-empty strings")
        if len(set(self.permitted_uses)) != len(self.permitted_uses):
            raise ValueError("permitted_uses must not contain duplicates")
        effective = _normalize_utc(self.effective_at, "effective_at")
        expires = _normalize_utc(self.expires_at, "expires_at")
        if expires <= effective:
            raise ValueError("expires_at must be later than effective_at")
        object.__setattr__(self, "effective_at", effective)
        object.__setattr__(self, "expires_at", expires)


@dataclass(frozen=True, slots=True)
class DatasetReadinessIssue:
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class USDailyEquityReadinessReport:
    ready_for_internal_research: bool
    blocking_reasons: tuple[DatasetReadinessIssue, ...]
    instrument_id: str | None
    dataset_sha256: str | None
    corporate_action_sha256: str | None
    scope: str = "internal US equity research only"

    def __post_init__(self) -> None:
        if not isinstance(self.ready_for_internal_research, bool):
            raise TypeError("ready_for_internal_research must be a boolean")
        if not isinstance(self.blocking_reasons, tuple):
            raise TypeError("blocking_reasons must be an immutable tuple")
        if self.ready_for_internal_research and self.blocking_reasons:
            raise ValueError("a ready dataset cannot contain blocking reasons")
        if not self.ready_for_internal_research and not self.blocking_reasons:
            raise ValueError("a blocked dataset requires at least one reason")
        if self.scope != "internal US equity research only":
            raise ValueError("dataset readiness scope cannot be expanded")


def evaluate_us_daily_equity_readiness(
    bars: Sequence[MarketBar],
    manifest: DatasetManifest | None,
    *,
    verified_manifest_sha256: str | None,
    instrument_reference: USListedCommonStockReference | None,
    calendar_coverage: USMarketCalendarCoverage | None,
    rights_approval: DataRightsApproval | None,
    corporate_actions: EquityCorporateActionSnapshot | None,
    as_of: datetime,
) -> USDailyEquityReadinessReport:
    """Evaluate whether one raw US daily-equity snapshot is fit for internal research.

    The caller may pass verified_manifest_sha256 only from a successful
    verify_dataset_manifest call against the actual local file and sidecar.
    This evaluator cannot independently inspect the filesystem or authenticate
    provider and reviewer statements.
    """
    if verified_manifest_sha256 is not None and (
        not isinstance(verified_manifest_sha256, str)
        or not _SHA256_PATTERN.fullmatch(verified_manifest_sha256)
    ):
        raise ValueError("verified_manifest_sha256 must be a lowercase SHA-256 digest or null")
    instant = _normalize_utc(as_of, "as_of")
    issues: list[DatasetReadinessIssue] = []

    if not bars:
        issues.append(DatasetReadinessIssue(
            "empty_dataset",
            "US equity dataset contains no market bars",
        ))
        materialized: list[MarketBar] = []
    else:
        materialized = list(bars)
        validation = validate_bars(materialized)
        if not validation.is_valid:
            codes = sorted({item.code for item in validation.issues})
            issues.append(DatasetReadinessIssue(
                "invalid_market_bars",
                f"market bars failed canonical validation: {', '.join(codes)}",
            ))

    instrument_ids = {bar.instrument_id for bar in materialized}
    instrument_id = next(iter(instrument_ids)) if len(instrument_ids) == 1 else None
    if len(instrument_ids) != 1:
        issues.append(DatasetReadinessIssue(
            "mixed_or_missing_instrument",
            "dataset must contain exactly one stable instrument identifier",
        ))
    elif instrument_id is not None and not _US_INSTRUMENT_PATTERN.fullmatch(instrument_id):
        issues.append(DatasetReadinessIssue(
            "non_us_primary_listing_identity",
            "instrument identifier must use XNAS:TICKER or XNYS:TICKER identity",
        ))

    for field_name, expected, code in (
        ("asset_class", AssetClass.EQUITY, "non_equity_asset"),
        ("timeframe", "1d", "non_daily_timeframe"),
        ("currency", "USD", "non_usd_quote_currency"),
        ("volume_unit", "shares", "invalid_equity_volume_unit"),
        ("volume_type", VolumeType.TRADED, "equity_traded_volume_missing"),
        ("adjustment", "unadjusted", "raw_price_series_required"),
    ):
        values = {getattr(bar, field_name) for bar in materialized}
        if not values or values != {expected}:
            issues.append(DatasetReadinessIssue(
                code,
                f"all bars must use {field_name}={getattr(expected, 'value', expected)}",
            ))

    if manifest is None:
        if verified_manifest_sha256 is not None:
            issues.append(DatasetReadinessIssue(
                "manifest_verification_without_manifest",
                "a verified manifest digest was supplied without a manifest",
            ))
        issues.append(DatasetReadinessIssue(
            "dataset_manifest_missing",
            "a provenance manifest is required",
        ))
        manifest_sha256 = None
    else:
        manifest_sha256 = manifest.sha256
        if verified_manifest_sha256 != manifest.sha256:
            issues.append(DatasetReadinessIssue(
                "dataset_manifest_not_verified",
                "the exact manifest SHA-256 must be verified against the actual dataset file",
            ))
        if instrument_id is not None and manifest.instrument_id != instrument_id:
            issues.append(DatasetReadinessIssue(
                "manifest_instrument_mismatch",
                "manifest instrument does not match the market bars",
            ))
        if manifest.asset_class != AssetClass.EQUITY.value:
            issues.append(DatasetReadinessIssue(
                "manifest_asset_class_mismatch",
                "manifest asset class must be equity",
            ))
        if manifest.timeframe != "1d":
            issues.append(DatasetReadinessIssue(
                "manifest_timeframe_mismatch",
                "manifest timeframe must be 1d",
            ))
        if manifest.currency != "USD":
            issues.append(DatasetReadinessIssue(
                "manifest_currency_mismatch",
                "manifest currency must be USD",
            ))
        if manifest.adjustment_policy != "unadjusted":
            issues.append(DatasetReadinessIssue(
                "manifest_raw_prices_required",
                "manifest must describe raw unadjusted prices",
            ))
        if manifest.corporate_action_coverage.casefold() not in {
            "complete",
            "verified_complete",
        }:
            issues.append(DatasetReadinessIssue(
                "manifest_corporate_action_coverage_not_complete",
                "manifest must declare complete corporate-action coverage",
            ))
        if manifest.row_count != len(materialized):
            issues.append(DatasetReadinessIssue(
                "manifest_row_count_mismatch",
                "manifest row count does not match market bars",
            ))
        if materialized:
            start = min(bar.timestamp.astimezone(UTC) for bar in materialized)
            end = max(bar.timestamp.astimezone(UTC) for bar in materialized)
            if manifest.start_timestamp != start.isoformat().replace("+00:00", "Z"):
                issues.append(DatasetReadinessIssue(
                    "manifest_start_mismatch",
                    "manifest start timestamp does not match market bars",
                ))
            if manifest.end_timestamp != end.isoformat().replace("+00:00", "Z"):
                issues.append(DatasetReadinessIssue(
                    "manifest_end_mismatch",
                    "manifest end timestamp does not match market bars",
                ))
            if len({bar.venue for bar in materialized}) != 1:
                issues.append(DatasetReadinessIssue(
                    "mixed_data_venues",
                    "dataset must use one provider/data venue",
                ))
            if len({bar.venue for bar in materialized}) == 1 and (
                manifest.venue != materialized[0].venue
            ):
                issues.append(DatasetReadinessIssue(
                    "manifest_venue_mismatch",
                    "manifest data venue does not match market bars",
                ))
            if len({bar.source for bar in materialized}) != 1:
                issues.append(DatasetReadinessIssue(
                    "mixed_data_sources",
                    "dataset must use one provider source",
                ))
            if len({bar.instrument_id for bar in materialized}) == 1 and (
                manifest.source != materialized[0].source
            ):
                issues.append(DatasetReadinessIssue(
                    "manifest_source_mismatch",
                    "manifest source does not match market bars",
                ))

    if instrument_reference is None:
        issues.append(DatasetReadinessIssue(
            "instrument_reference_missing",
            "a reference-master record identifying an eligible Nasdaq/NYSE common stock is required",
        ))
    elif instrument_id is not None and instrument_reference.instrument_id != instrument_id:
        issues.append(DatasetReadinessIssue(
            "instrument_reference_mismatch",
            "instrument reference does not match the market bars",
        ))

    if calendar_coverage is None:
        issues.append(DatasetReadinessIssue(
            "market_calendar_coverage_missing",
            "a versioned Nasdaq/NYSE trading-calendar schedule is required",
        ))
    elif materialized:
        if instrument_id is not None:
            prefix = instrument_id.split(":", maxsplit=1)[0]
            expected_exchange = (
                USExchange.NASDAQ if prefix == USExchange.NASDAQ.value
                else USExchange.NYSE if prefix == USExchange.NYSE.value
                else None
            )
            if expected_exchange is not None and calendar_coverage.exchange is not expected_exchange:
                issues.append(DatasetReadinessIssue(
                    "market_calendar_exchange_mismatch",
                    "trading calendar exchange does not match the instrument listing",
                ))
        start_date = min(bar.timestamp.astimezone(UTC).date() for bar in materialized)
        end_date = max(bar.timestamp.astimezone(UTC).date() for bar in materialized)
        if calendar_coverage.coverage_start > start_date or calendar_coverage.coverage_end < end_date:
            issues.append(DatasetReadinessIssue(
                "market_calendar_history_incomplete",
                "trading calendar does not cover the full market-bar date range",
            ))
        expected_sessions = {
            session for session in calendar_coverage.session_dates
            if start_date <= session <= end_date
        }
        observed_sessions = {
            bar.timestamp.astimezone(UTC).date() for bar in materialized
        }
        missing_sessions = expected_sessions - observed_sessions
        unexpected_sessions = observed_sessions - expected_sessions
        if missing_sessions:
            issues.append(DatasetReadinessIssue(
                "market_data_sessions_missing",
                f"market data is missing {len(missing_sessions)} expected exchange session(s)",
            ))
        if unexpected_sessions:
            issues.append(DatasetReadinessIssue(
                "market_data_contains_non_session_dates",
                f"market data contains {len(unexpected_sessions)} date(s) absent from the exchange calendar",
            ))

    if rights_approval is None:
        issues.append(DatasetReadinessIssue(
            "data_rights_approval_missing",
            "an explicit rights approval bound to this exact dataset is required",
        ))
    elif manifest is not None:
        if rights_approval.dataset_sha256 != manifest.sha256:
            issues.append(DatasetReadinessIssue(
                "data_rights_dataset_mismatch",
                "rights approval is not bound to this exact dataset checksum",
            ))
        if rights_approval.provider != manifest.provider:
            issues.append(DatasetReadinessIssue(
                "data_rights_provider_mismatch",
                "rights approval provider does not match dataset provenance",
            ))
        if not rights_approval.effective_at <= instant < rights_approval.expires_at:
            issues.append(DatasetReadinessIssue(
                "data_rights_approval_expired_or_not_yet_effective",
                "rights approval is not active at the evaluation time",
            ))
        missing_uses = sorted(_REQUIRED_INTERNAL_USES - set(rights_approval.permitted_uses))
        if missing_uses:
            issues.append(DatasetReadinessIssue(
                "required_internal_data_rights_missing",
                f"rights approval does not permit: {', '.join(missing_uses)}",
            ))

    corporate_action_sha256: str | None = None
    if corporate_actions is None:
        issues.append(DatasetReadinessIssue(
            "corporate_action_snapshot_missing",
            "a corporate-action snapshot covering the full bar history is required",
        ))
    else:
        corporate_action_sha256 = corporate_actions.sha256
        action_report = validate_corporate_action_snapshot(corporate_actions)
        for action_issue in action_report.issues:
            issues.append(DatasetReadinessIssue(
                action_issue.code,
                action_issue.message,
            ))
        if instrument_id is not None and corporate_actions.instrument_id != instrument_id:
            issues.append(DatasetReadinessIssue(
                "corporate_action_snapshot_instrument_mismatch",
                "corporate-action snapshot instrument does not match market bars",
            ))
        if materialized:
            start_date = min(bar.timestamp.astimezone(UTC).date() for bar in materialized)
            end_date = max(bar.timestamp.astimezone(UTC).date() for bar in materialized)
            if corporate_actions.coverage_start > start_date:
                issues.append(DatasetReadinessIssue(
                    "corporate_action_history_starts_too_late",
                    "corporate-action coverage starts after the first market bar",
                ))
            if corporate_actions.coverage_end < end_date:
                issues.append(DatasetReadinessIssue(
                    "corporate_action_history_ends_too_early",
                    "corporate-action coverage ends before the last market bar",
                ))

    return USDailyEquityReadinessReport(
        ready_for_internal_research=not issues,
        blocking_reasons=tuple(issues),
        instrument_id=instrument_id,
        dataset_sha256=manifest_sha256,
        corporate_action_sha256=corporate_action_sha256,
    )
