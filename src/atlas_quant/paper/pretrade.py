"""Combined pre-trade gate: qualified Shariah review plus independent risk."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import re

from atlas_quant.compliance.policy import (
    ComplianceDecision,
    ReviewStatus,
    ShariahPolicy,
    ShariahReview,
    evaluate_trade,
)
from atlas_quant.paper.contracts import OrderIntent, RiskDecision, RiskOutcome
from atlas_quant.paper.risk import RiskContext, RiskEngine

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def order_intent_fingerprint(intent: OrderIntent) -> str:
    """Hash every policy-, risk- and execution-relevant field of an order intent."""
    if not isinstance(intent, OrderIntent):
        raise TypeError("intent must be an OrderIntent")
    proposal = intent.proposal
    payload = {
        "intent_id": intent.intent_id,
        "instrument_id": proposal.instrument_id,
        "asset_class": proposal.asset_class.value,
        "side": proposal.side.value,
        "transaction_kind": proposal.transaction_kind.value,
        "cash_funded": proposal.cash_funded,
        "borrowed_funds": proposal.borrowed_funds,
        "leverage": proposal.leverage,
        "interest_or_swap_charge": proposal.interest_or_swap_charge,
        "short_selling": proposal.short_selling,
        "ownership_confirmed": proposal.ownership_confirmed,
        "possession_confirmed": proposal.possession_confirmed,
        "same_session_settlement": proposal.same_session_settlement,
        "fx_sarf_review_confirmed": proposal.fx_sarf_review_confirmed,
        "quantity": str(intent.quantity),
        "quote_currency": intent.quote_currency,
        "strategy_id": intent.strategy_id,
        "strategy_version": intent.strategy_version,
        "proposed_at": intent.proposed_at.isoformat(),
        "reference_price": (
            str(intent.reference_price) if intent.reference_price is not None else None
        ),
        "signal_id": intent.signal_id,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class PreTradeDecision:
    """Immutable record that both independent gates evaluated the same intent."""

    decision_id: str
    intent_id: str
    evaluated_at: datetime
    compliance_decision: ComplianceDecision
    risk_decision: RiskDecision
    review: ShariahReview | None
    allowed: bool
    intent_fingerprint: str
    account_evidence_snapshot_id: str | None = None
    account_evidence_snapshot_hash: str | None = None

    def __post_init__(self) -> None:
        if not self.decision_id.strip() or any(c.isspace() for c in self.decision_id):
            raise ValueError("decision_id must be a non-empty identifier")
        if not self.intent_id.strip() or any(c.isspace() for c in self.intent_id):
            raise ValueError("intent_id must be a non-empty identifier")
        if self.evaluated_at.tzinfo is None or self.evaluated_at.utcoffset() is None:
            raise ValueError("evaluated_at must be timezone-aware")
        object.__setattr__(self, "evaluated_at", self.evaluated_at.astimezone(UTC))
        if not isinstance(self.compliance_decision, ComplianceDecision):
            raise TypeError("compliance_decision must be a ComplianceDecision")
        if not isinstance(self.risk_decision, RiskDecision):
            raise TypeError("risk_decision must be a RiskDecision")
        if self.risk_decision.intent_id != self.intent_id:
            raise ValueError("risk decision intent_id does not match pre-trade intent_id")
        if self.risk_decision.evaluated_at != self.evaluated_at:
            raise ValueError("risk and pre-trade decisions must share an evaluation timestamp")
        if not self.risk_decision.applied_rules:
            raise ValueError("a pre-trade decision requires recorded risk rules")
        if self.review is not None:
            if not isinstance(self.review, ShariahReview):
                raise TypeError("review must be a ShariahReview or None")
            if not isinstance(self.review.status, ReviewStatus):
                raise TypeError("review.status must be a ReviewStatus")
        if self.compliance_decision.policy_checks_passed:
            if self.compliance_decision.review_required and self.review is None:
                raise ValueError("a passed Shariah decision requires its review evidence")
            if self.review is not None:
                if self.review.status is not ReviewStatus.APPROVED:
                    raise ValueError("a passed Shariah decision cannot carry an unapproved review")
                if not all((
                    self.review.reviewer.strip(),
                    self.review.methodology.strip(),
                    self.review.decision_reference.strip(),
                )):
                    raise ValueError("approved Shariah review evidence must be complete")
                if (
                    self.review.reviewed_at.tzinfo is None
                    or self.review.expires_at.tzinfo is None
                ):
                    raise ValueError("approved Shariah review dates must be timezone-aware")
                if (
                    self.review.reviewed_at.astimezone(UTC) > self.evaluated_at
                    or self.review.expires_at.astimezone(UTC) <= self.evaluated_at
                ):
                    raise ValueError("approved Shariah review must be current at evaluation time")
        if not isinstance(self.allowed, bool):
            raise TypeError("allowed must be a boolean")
        expected_allowed = (
            self.compliance_decision.policy_checks_passed
            and self.risk_decision.outcome is RiskOutcome.APPROVED
        )
        if self.allowed is not expected_allowed:
            raise ValueError("allowed must require both Shariah and risk approval")
        if not isinstance(self.intent_fingerprint, str) or not _SHA256_PATTERN.fullmatch(
            self.intent_fingerprint
        ):
            raise ValueError("intent_fingerprint must be the SHA-256 of the evaluated OrderIntent")
        if self.account_evidence_snapshot_id is not None and (
            not isinstance(self.account_evidence_snapshot_id, str)
            or not self.account_evidence_snapshot_id.strip()
            or len(self.account_evidence_snapshot_id) > 128
            or any(character.isspace() for character in self.account_evidence_snapshot_id)
        ):
            raise ValueError("account_evidence_snapshot_id must be a non-empty identifier")
        if self.account_evidence_snapshot_hash is not None and (
            not isinstance(self.account_evidence_snapshot_hash, str)
            or not _SHA256_PATTERN.fullmatch(self.account_evidence_snapshot_hash)
        ):
            raise ValueError("account_evidence_snapshot_hash must be a lowercase SHA-256 digest")
        if (self.account_evidence_snapshot_id is None) != (
            self.account_evidence_snapshot_hash is None
        ):
            raise ValueError("account evidence snapshot ID and hash must be supplied together")

    @property
    def rejection_code(self) -> str | None:
        if not self.compliance_decision.policy_checks_passed:
            return self.compliance_decision.code
        if self.risk_decision.outcome is RiskOutcome.REJECTED:
            return self.risk_decision.rejection_codes[0]
        return None

    def to_payload(self) -> dict[str, object]:
        review_payload: dict[str, str] | None = None
        if self.review is not None:
            review_payload = {
                "instrument_id": self.review.instrument_id,
                "status": self.review.status.value,
                "reviewer": self.review.reviewer,
                "methodology": self.review.methodology,
                "decision_reference": self.review.decision_reference,
                "reviewed_at": self.review.reviewed_at.isoformat(),
                "expires_at": self.review.expires_at.isoformat(),
                "transaction_scope": self.review.transaction_scope,
            }
        return {
            "decision_id": self.decision_id,
            "intent_id": self.intent_id,
            "intent_fingerprint": self.intent_fingerprint,
            "account_evidence_snapshot_id": self.account_evidence_snapshot_id,
            "account_evidence_snapshot_hash": self.account_evidence_snapshot_hash,
            "evaluated_at": self.evaluated_at.isoformat(),
            "allowed": self.allowed,
            "rejection_code": self.rejection_code,
            "compliance": {
                "policy_checks_passed": self.compliance_decision.policy_checks_passed,
                "code": self.compliance_decision.code,
                "explanation": self.compliance_decision.explanation,
                "policy_version": self.compliance_decision.policy_version,
                "review_required": self.compliance_decision.review_required,
            },
            "risk": {
                "decision_id": self.risk_decision.decision_id,
                "intent_id": self.risk_decision.intent_id,
                "outcome": self.risk_decision.outcome.value,
                "evaluated_at": self.risk_decision.evaluated_at.isoformat(),
                "policy_version": self.risk_decision.policy_version,
                "applied_rules": list(self.risk_decision.applied_rules),
                "rejection_codes": list(self.risk_decision.rejection_codes),
                "explanation": self.risk_decision.explanation,
            },
            "review": review_payload,
        }


    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> PreTradeDecision:
        """Reconstruct a persisted pre-trade record; never accept it from a client."""
        if not isinstance(payload, Mapping):
            raise TypeError("pre-trade payload must be an object")

        def object_field(value: object, field: str) -> Mapping[str, object]:
            if not isinstance(value, Mapping):
                raise ValueError(f"{field} must be an object")
            return value

        def string_field(value: object, field: str) -> str:
            if not isinstance(value, str) or not value:
                raise ValueError(f"{field} must be a non-empty string")
            return value

        def bool_field(value: object, field: str) -> bool:
            if not isinstance(value, bool):
                raise ValueError(f"{field} must be a boolean")
            return value

        def timestamp_field(value: object, field: str) -> datetime:
            raw = string_field(value, field)
            try:
                parsed = datetime.fromisoformat(raw)
            except ValueError:
                raise ValueError(f"{field} must be an ISO timestamp") from None
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError(f"{field} must include a timezone")
            return parsed.astimezone(UTC)

        compliance_payload = object_field(payload.get("compliance"), "compliance")
        risk_payload = object_field(payload.get("risk"), "risk")
        review_payload = payload.get("review")
        review: ShariahReview | None = None
        if review_payload is not None:
            review_data = object_field(review_payload, "review")
            review = ShariahReview(
                instrument_id=string_field(review_data.get("instrument_id"), "review.instrument_id"),
                status=ReviewStatus(string_field(review_data.get("status"), "review.status")),
                reviewer=string_field(review_data.get("reviewer"), "review.reviewer"),
                methodology=string_field(review_data.get("methodology"), "review.methodology"),
                decision_reference=string_field(
                    review_data.get("decision_reference"), "review.decision_reference"
                ),
                reviewed_at=timestamp_field(review_data.get("reviewed_at"), "review.reviewed_at"),
                expires_at=timestamp_field(review_data.get("expires_at"), "review.expires_at"),
                transaction_scope=string_field(
                    review_data.get("transaction_scope"), "review.transaction_scope"
                ),
            )

        applied_rules = risk_payload.get("applied_rules")
        rejection_codes = risk_payload.get("rejection_codes")
        if not isinstance(applied_rules, list) or not all(
            isinstance(value, str) for value in applied_rules
        ):
            raise ValueError("risk.applied_rules must be a list of strings")
        if not isinstance(rejection_codes, list) or not all(
            isinstance(value, str) for value in rejection_codes
        ):
            raise ValueError("risk.rejection_codes must be a list of strings")

        risk = RiskDecision(
            decision_id=string_field(risk_payload.get("decision_id"), "risk.decision_id"),
            intent_id=string_field(risk_payload.get("intent_id"), "risk.intent_id"),
            outcome=RiskOutcome(string_field(risk_payload.get("outcome"), "risk.outcome")),
            evaluated_at=timestamp_field(risk_payload.get("evaluated_at"), "risk.evaluated_at"),
            policy_version=string_field(risk_payload.get("policy_version"), "risk.policy_version"),
            applied_rules=tuple(applied_rules),
            rejection_codes=tuple(rejection_codes),
            explanation=string_field(risk_payload.get("explanation"), "risk.explanation"),
        )
        compliance = ComplianceDecision(
            policy_checks_passed=bool_field(
                compliance_payload.get("policy_checks_passed"),
                "compliance.policy_checks_passed",
            ),
            code=string_field(compliance_payload.get("code"), "compliance.code"),
            explanation=string_field(
                compliance_payload.get("explanation"), "compliance.explanation"
            ),
            policy_version=string_field(
                compliance_payload.get("policy_version"), "compliance.policy_version"
            ),
            review_required=bool_field(
                compliance_payload.get("review_required"), "compliance.review_required"
            ),
        )
        return cls(
            decision_id=string_field(payload.get("decision_id"), "decision_id"),
            intent_id=string_field(payload.get("intent_id"), "intent_id"),
            evaluated_at=timestamp_field(payload.get("evaluated_at"), "evaluated_at"),
            compliance_decision=compliance,
            risk_decision=risk,
            review=review,
            allowed=bool_field(payload.get("allowed"), "allowed"),
            intent_fingerprint=string_field(
                payload.get("intent_fingerprint"), "intent_fingerprint"
            ),
            account_evidence_snapshot_id=(
                string_field(payload.get("account_evidence_snapshot_id"), "account_evidence_snapshot_id")
                if payload.get("account_evidence_snapshot_id") is not None else None
            ),
            account_evidence_snapshot_hash=(
                string_field(payload.get("account_evidence_snapshot_hash"), "account_evidence_snapshot_hash")
                if payload.get("account_evidence_snapshot_hash") is not None else None
            ),
        )


def evaluate_pretrade(
    intent: OrderIntent,
    review: ShariahReview | None,
    risk_engine: RiskEngine,
    risk_context: RiskContext,
    *,
    decision_id: str,
    shariah_policy: ShariahPolicy | None = None,
    account_evidence_snapshot_id: str | None = None,
    account_evidence_snapshot_hash: str | None = None,
) -> PreTradeDecision:
    """Run both gates; a paper order is eligible only when both approve."""
    policy = shariah_policy if shariah_policy is not None else ShariahPolicy()
    compliance = evaluate_trade(
        intent.proposal,
        review,
        policy,
        now=risk_context.now,
    )
    risk = risk_engine.evaluate(
        intent,
        risk_context,
        decision_id=f"{decision_id}-risk",
    )
    allowed = compliance.policy_checks_passed and risk.outcome is RiskOutcome.APPROVED
    return PreTradeDecision(
        decision_id=decision_id,
        intent_id=intent.intent_id,
        evaluated_at=risk_context.now,
        compliance_decision=compliance,
        risk_decision=risk,
        review=review,
        allowed=allowed,
        intent_fingerprint=order_intent_fingerprint(intent),
        account_evidence_snapshot_id=account_evidence_snapshot_id,
        account_evidence_snapshot_hash=account_evidence_snapshot_hash,
    )
