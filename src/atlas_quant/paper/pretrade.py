"""Combined pre-trade gate: qualified Shariah review plus independent risk."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from atlas_quant.compliance.policy import (
    ComplianceDecision,
    ReviewStatus,
    ShariahPolicy,
    ShariahReview,
    evaluate_trade,
)
from atlas_quant.paper.contracts import OrderIntent, RiskDecision, RiskOutcome
from atlas_quant.paper.risk import RiskContext, RiskEngine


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
                "outcome": self.risk_decision.outcome.value,
                "evaluated_at": self.risk_decision.evaluated_at.isoformat(),
                "policy_version": self.risk_decision.policy_version,
                "applied_rules": list(self.risk_decision.applied_rules),
                "rejection_codes": list(self.risk_decision.rejection_codes),
                "explanation": self.risk_decision.explanation,
            },
            "review": review_payload,
        }


def evaluate_pretrade(
    intent: OrderIntent,
    review: ShariahReview | None,
    risk_engine: RiskEngine,
    risk_context: RiskContext,
    *,
    decision_id: str,
    shariah_policy: ShariahPolicy | None = None,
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
    )
