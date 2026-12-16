"""Typed, paper-only contracts for future FX settlement evidence.

These records validate structure and timestamps only. They do not authenticate
an evidence source, move money, mutate the portfolio ledger, or enable FX.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum


_CURRENCY_CODE = re.compile(r"^[A-Z]{3}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _require_text(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty")


def _require_identifier(value: str, field_name: str) -> None:
    _require_text(value, field_name)
    if any(character.isspace() for character in value):
        raise ValueError(f"{field_name} must not contain whitespace")


def _normalize_timestamp(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _require_positive_decimal(value: Decimal, field_name: str) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must use Decimal; binary floats are not accepted")
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{field_name} must be a finite positive Decimal")


class SettlementLegDirection(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


class SettlementLegStatus(StrEnum):
    PENDING = "pending"
    FINAL = "final"
    REVERSED = "reversed"


class SettlementEvidenceClass(StrEnum):
    TEST_FIXTURE = "test_fixture"
    MANUAL_UNVERIFIED = "manual_unverified"
    EXTERNAL_ATTESTATION_CLAIM = "external_attestation_claim"


@dataclass(frozen=True, slots=True)
class CurrencyAmount:
    """Positive amount in a three-letter currency code.

    This checks the ISO-4217 code shape, not membership in a live currency
    registry. Currency-specific minor-unit quantisation is a later ledger task.
    """

    currency: str
    amount: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.currency, str) or not _CURRENCY_CODE.fullmatch(self.currency):
            raise ValueError("currency must be a three-letter uppercase code")
        _require_positive_decimal(self.amount, "amount")


@dataclass(frozen=True, slots=True)
class FXExchangeProposal:
    """One exact, quoted spot exchange proposal; it is not an order."""

    proposal_id: str
    idempotency_key: str
    sell: CurrencyAmount
    buy: CurrencyAmount
    quote_rate: Decimal
    venue_id: str
    contract_id: str
    review_reference: str
    quoted_at: datetime
    expires_at: datetime
    fee: CurrencyAmount | None = None

    def __post_init__(self) -> None:
        for field_name in (
            "proposal_id",
            "idempotency_key",
            "venue_id",
            "contract_id",
            "review_reference",
        ):
            _require_identifier(getattr(self, field_name), field_name)
        if not isinstance(self.sell, CurrencyAmount):
            raise TypeError("sell must be a CurrencyAmount")
        if not isinstance(self.buy, CurrencyAmount):
            raise TypeError("buy must be a CurrencyAmount")
        if self.sell.currency == self.buy.currency:
            raise ValueError("sell and buy currencies must be different")
        _require_positive_decimal(self.quote_rate, "quote_rate")
        if self.fee is not None and not isinstance(self.fee, CurrencyAmount):
            raise TypeError("fee must be a CurrencyAmount or None")
        quoted = _normalize_timestamp(self.quoted_at, "quoted_at")
        expires = _normalize_timestamp(self.expires_at, "expires_at")
        if expires <= quoted:
            raise ValueError("expires_at must be later than quoted_at")
        object.__setattr__(self, "quoted_at", quoted)
        object.__setattr__(self, "expires_at", expires)


@dataclass(frozen=True, slots=True)
class SettlementLegEvidence:
    """Evidence for one currency debit or credit leg.

    A credit is not treated as available until it is final and has an
    availability timestamp. A debit and a credit remain separate records.
    """

    direction: SettlementLegDirection
    amount: CurrencyAmount
    transaction_reference: str
    status: SettlementLegStatus
    occurred_at: datetime
    finalized_at: datetime | None = None
    available_at: datetime | None = None
    reversed_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.direction, SettlementLegDirection):
            raise TypeError("direction must be a SettlementLegDirection")
        if not isinstance(self.amount, CurrencyAmount):
            raise TypeError("amount must be a CurrencyAmount")
        _require_identifier(self.transaction_reference, "transaction_reference")
        if not isinstance(self.status, SettlementLegStatus):
            raise TypeError("status must be a SettlementLegStatus")

        occurred = _normalize_timestamp(self.occurred_at, "occurred_at")
        finalized = (
            _normalize_timestamp(self.finalized_at, "finalized_at")
            if self.finalized_at is not None
            else None
        )
        available = (
            _normalize_timestamp(self.available_at, "available_at")
            if self.available_at is not None
            else None
        )
        reversed_time = (
            _normalize_timestamp(self.reversed_at, "reversed_at")
            if self.reversed_at is not None
            else None
        )

        if self.status is SettlementLegStatus.PENDING:
            if any(value is not None for value in (finalized, available, reversed_time)):
                raise ValueError("pending legs cannot carry finality, availability or reversal timestamps")
        elif self.status is SettlementLegStatus.FINAL:
            if finalized is None:
                raise ValueError("final legs require finalized_at")
            if finalized < occurred:
                raise ValueError("finalized_at cannot precede occurred_at")
            if reversed_time is not None:
                raise ValueError("final legs cannot carry reversed_at")
            if self.direction is SettlementLegDirection.CREDIT:
                if available is None:
                    raise ValueError("final credit legs require available_at")
                if available < finalized:
                    raise ValueError("available_at cannot precede finalized_at")
            elif available is not None:
                raise ValueError("debit legs must not carry available_at")
        elif self.status is SettlementLegStatus.REVERSED:
            if reversed_time is None:
                raise ValueError("reversed legs require reversed_at")
            if reversed_time < occurred:
                raise ValueError("reversed_at cannot precede occurred_at")
            if finalized is not None and reversed_time < finalized:
                raise ValueError("reversed_at cannot precede finalized_at")
            if available is not None:
                raise ValueError("reversed legs cannot carry available_at")

        object.__setattr__(self, "occurred_at", occurred)
        object.__setattr__(self, "finalized_at", finalized)
        object.__setattr__(self, "available_at", available)
        object.__setattr__(self, "reversed_at", reversed_time)


@dataclass(frozen=True, slots=True)
class SettlementValidation:
    """Structural validation result; never an instruction to post balances."""

    proposal_id: str
    checked_at: datetime
    issues: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_identifier(self.proposal_id, "proposal_id")
        object.__setattr__(self, "checked_at", _normalize_timestamp(self.checked_at, "checked_at"))
        if not isinstance(self.issues, tuple):
            raise TypeError("issues must be an immutable tuple")
        if len(self.issues) != len(set(self.issues)):
            raise ValueError("issues cannot contain duplicates")

    @property
    def mechanically_consistent(self) -> bool:
        return not self.issues

    @property
    def external_authentication_established(self) -> bool:
        """The contract layer cannot authenticate the source of supplied evidence."""
        return False

    @property
    def ledger_posting_enabled(self) -> bool:
        """FX settlement is not connected to PaperLedger in this milestone."""
        return False


@dataclass(frozen=True, slots=True)
class FXSettlementEvidence:
    """Sanitised evidence package for a proposal's separate debit and credit legs."""

    evidence_id: str
    proposal_id: str
    source_debit: SettlementLegEvidence
    destination_credit: SettlementLegEvidence
    evidence_class: SettlementEvidenceClass
    evidence_origin: str
    evidence_sha256: str
    review_reference: str
    captured_at: datetime

    def __post_init__(self) -> None:
        _require_identifier(self.evidence_id, "evidence_id")
        _require_identifier(self.proposal_id, "proposal_id")
        if not isinstance(self.source_debit, SettlementLegEvidence):
            raise TypeError("source_debit must be SettlementLegEvidence")
        if not isinstance(self.destination_credit, SettlementLegEvidence):
            raise TypeError("destination_credit must be SettlementLegEvidence")
        if self.source_debit.direction is not SettlementLegDirection.DEBIT:
            raise ValueError("source_debit must have debit direction")
        if self.destination_credit.direction is not SettlementLegDirection.CREDIT:
            raise ValueError("destination_credit must have credit direction")
        if not isinstance(self.evidence_class, SettlementEvidenceClass):
            raise TypeError("evidence_class must be a SettlementEvidenceClass")
        _require_text(self.evidence_origin, "evidence_origin")
        if not isinstance(self.evidence_sha256, str) or not _SHA256.fullmatch(
            self.evidence_sha256.lower()
        ):
            raise ValueError("evidence_sha256 must be a 64-character SHA-256 hex digest")
        object.__setattr__(self, "evidence_sha256", self.evidence_sha256.lower())
        _require_identifier(self.review_reference, "review_reference")
        captured = _normalize_timestamp(self.captured_at, "captured_at")
        timestamps = (
            self.source_debit.occurred_at,
            self.source_debit.finalized_at,
            self.source_debit.reversed_at,
            self.destination_credit.occurred_at,
            self.destination_credit.finalized_at,
            self.destination_credit.available_at,
            self.destination_credit.reversed_at,
        )
        if any(value is not None and value > captured for value in timestamps):
            raise ValueError("captured_at cannot precede a settlement evidence timestamp")
        object.__setattr__(self, "captured_at", captured)

    def validate_against(
        self,
        proposal: FXExchangeProposal,
        *,
        checked_at: datetime,
    ) -> SettlementValidation:
        """Compare the package with its proposal and report structural issues.

        A clean result does not authenticate the evidence provider, establish
        ownership, approve a venue, or permit ledger posting.
        """
        if not isinstance(proposal, FXExchangeProposal):
            raise TypeError("proposal must be an FXExchangeProposal")
        checked = _normalize_timestamp(checked_at, "checked_at")
        issues: list[str] = []

        if self.proposal_id != proposal.proposal_id:
            issues.append("proposal_id_mismatch")
        if checked < self.captured_at:
            issues.append("evidence_captured_in_future")

        if self.source_debit.amount.currency != proposal.sell.currency:
            issues.append("source_debit_currency_mismatch")
        if self.source_debit.amount.amount != proposal.sell.amount:
            issues.append("source_debit_amount_mismatch")
        if self.destination_credit.amount.currency != proposal.buy.currency:
            issues.append("destination_credit_currency_mismatch")
        if self.destination_credit.amount.amount != proposal.buy.amount:
            issues.append("destination_credit_amount_mismatch")

        if self.source_debit.occurred_at < proposal.quoted_at:
            issues.append("debit_before_quote")
        if self.source_debit.occurred_at >= proposal.expires_at:
            issues.append("debit_after_quote_expiry")
        if self.destination_credit.occurred_at < self.source_debit.occurred_at:
            issues.append("credit_before_debit")

        self._validate_leg("source_debit", self.source_debit, checked, issues)
        self._validate_leg("destination_credit", self.destination_credit, checked, issues)

        return SettlementValidation(
            proposal_id=proposal.proposal_id,
            checked_at=checked,
            issues=tuple(dict.fromkeys(issues)),
        )

    @staticmethod
    def _validate_leg(
        label: str,
        leg: SettlementLegEvidence,
        checked_at: datetime,
        issues: list[str],
    ) -> None:
        if leg.status is SettlementLegStatus.REVERSED:
            issues.append(f"{label}_reversed")
            return
        if leg.status is not SettlementLegStatus.FINAL:
            issues.append(f"{label}_not_final")
            return
        if leg.finalized_at is None or leg.finalized_at > checked_at:
            issues.append(f"{label}_not_final_as_of_check")
        if leg.direction is SettlementLegDirection.CREDIT:
            if leg.available_at is None or leg.available_at > checked_at:
                issues.append("destination_credit_not_available_as_of_check")
