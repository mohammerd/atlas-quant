"""Fail-closed policy checks; this module does not issue fatwas."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from atlas_quant.models import AssetClass

class ReviewStatus(StrEnum):
    UNKNOWN = "unknown"
    APPROVED = "approved"
    CONDITIONAL = "conditional"
    DISPUTED = "disputed"
    PROHIBITED = "prohibited"

class TransactionKind(StrEnum):
    SPOT = "spot"
    FORWARD = "forward"
    FUTURE = "future"
    OPTION = "option"
    PERPETUAL = "perpetual"
    CFD = "cfd"
    BINARY_OPTION = "binary_option"
    SPREAD_BET = "spread_bet"
    SHORT_SALE = "short_sale"

class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"

@dataclass(frozen=True, slots=True)
class ShariahReview:
    instrument_id: str
    status: ReviewStatus
    reviewer: str
    methodology: str
    decision_reference: str
    reviewed_at: datetime
    expires_at: datetime
    transaction_scope: str = "spot"

@dataclass(frozen=True, slots=True)
class TradeProposal:
    instrument_id: str
    asset_class: AssetClass
    side: Side
    transaction_kind: TransactionKind
    cash_funded: bool
    borrowed_funds: bool = False
    leverage: bool = False
    interest_or_swap_charge: bool = False
    short_selling: bool = False
    ownership_confirmed: bool = False
    possession_confirmed: bool = False
    same_session_settlement: bool = False
    fx_sarf_review_confirmed: bool = False

@dataclass(frozen=True, slots=True)
class ShariahPolicy:
    allow_equities: bool = True
    allow_fx: bool = False
    allow_crypto: bool = True
    require_crypto_spot_review: bool = False
    allow_commodities: bool = False
    policy_version: str = "0.2.0"

@dataclass(frozen=True, slots=True)
class ComplianceDecision:
    policy_checks_passed: bool
    code: str
    explanation: str
    policy_version: str
    review_required: bool = True

PROHIBITED_TRANSACTION_KINDS = {
    TransactionKind.FORWARD, TransactionKind.FUTURE, TransactionKind.OPTION,
    TransactionKind.PERPETUAL, TransactionKind.CFD, TransactionKind.BINARY_OPTION,
    TransactionKind.SPREAD_BET, TransactionKind.SHORT_SALE,
}

def evaluate_trade(
    proposal: TradeProposal, review: ShariahReview | None,
    policy: ShariahPolicy = ShariahPolicy(), *, now: datetime | None = None,
) -> ComplianceDecision:
    """Check local policy conditions; a pass is not a religious ruling."""
    now_utc = (now or datetime.now(UTC)).astimezone(UTC)

    def block(code: str, message: str) -> ComplianceDecision:
        return ComplianceDecision(False, code, message, policy.policy_version)

    if proposal.transaction_kind in PROHIBITED_TRANSACTION_KINDS:
        return block("prohibited_transaction_structure", "This transaction structure is excluded by Atlas policy.")
    if proposal.transaction_kind is not TransactionKind.SPOT:
        return block("unsupported_transaction_structure", "Only reviewed spot transactions are in the initial scope.")
    if not proposal.cash_funded or proposal.borrowed_funds or proposal.leverage:
        return block("financing_not_permitted", "The proposal must be fully cash-funded without borrowing or leverage.")
    if proposal.interest_or_swap_charge:
        return block("interest_charge_detected", "Interest, financing or swap charges are excluded.")
    if proposal.short_selling or (proposal.side is Side.SELL and not proposal.ownership_confirmed):
        return block("ownership_not_established", "Selling requires confirmed ownership; short selling is excluded.")
    if proposal.side is Side.SELL and not proposal.possession_confirmed:
        return block("possession_not_established", "Selling requires possession evidence under the adopted policy.")

    enabled = {
        AssetClass.EQUITY: policy.allow_equities,
        AssetClass.FX: policy.allow_fx,
        AssetClass.CRYPTO: policy.allow_crypto,
        AssetClass.COMMODITY: policy.allow_commodities,
        AssetClass.OTHER: False,
    }[proposal.asset_class]
    if not enabled:
        return block("asset_class_disabled", f"{proposal.asset_class.value} transactions are disabled.")

    review_required = (
        proposal.asset_class is not AssetClass.CRYPTO
        or policy.require_crypto_spot_review
    )
    if review is None and review_required:
        return block("missing_shariah_review", "No qualified-adviser review record is attached.")
    if review is not None:
        if review.instrument_id != proposal.instrument_id or review.transaction_scope != "spot":
            return block("review_scope_mismatch", "The review does not cover this exact instrument and spot scope.")
        if review.status is not ReviewStatus.APPROVED:
            return block("review_not_approved", f"Review status is {review.status.value}; approval is required.")
        if not all((review.reviewer.strip(), review.methodology.strip(), review.decision_reference.strip())):
            return block("incomplete_review_evidence", "Reviewer, methodology and decision reference are required.")
        if review.reviewed_at.tzinfo is None or review.expires_at.tzinfo is None:
            return block("invalid_review_dates", "Review dates must be timezone-aware.")
        if review.reviewed_at.astimezone(UTC) > now_utc:
            return block("future_review_date", "The review cannot be dated in the future.")
        if review.expires_at.astimezone(UTC) <= now_utc:
            return block("expired_shariah_review", "The Shariah review has expired.")

    if proposal.asset_class is AssetClass.FX:
        if not proposal.fx_sarf_review_confirmed:
            return block("fx_sarf_conditions_unverified", "Explicit sarf review is required.")
        if not proposal.same_session_settlement or not proposal.possession_confirmed:
            return block("fx_settlement_not_verified", "FX settlement and possession must be verified.")
    explanation = (
        "Cash-funded crypto spot is enabled by Atlas policy; futures and derivatives remain excluded. "
        "This software setting is not a fatwa or proof that a specific token is permissible."
        if proposal.asset_class is AssetClass.CRYPTO
        else "Configured policy checks passed only; this is not a fatwa or an instruction to trade."
    )
    return ComplianceDecision(
        True, "policy_checks_passed", explanation, policy.policy_version,
        review_required,
    )
