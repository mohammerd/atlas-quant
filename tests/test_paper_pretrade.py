from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import (
    ReviewStatus,
    ShariahPolicy,
    ShariahReview,
    Side,
    TradeProposal,
    TransactionKind,
)
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import (
    CashBalance,
    OrderIntent,
    PortfolioSnapshot,
    RiskDecision,
    RiskOutcome,
)
from atlas_quant.paper.pretrade import (
    PreTradeDecision,
    evaluate_pretrade,
    order_intent_fingerprint,
)
from atlas_quant.paper.risk import MarketDataStatus, RiskContext, RiskEngine

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)


def make_intent(
    *,
    asset_class=AssetClass.EQUITY,
    quantity="1",
    transaction_kind=TransactionKind.SPOT,
):
    return OrderIntent(
        intent_id="intent-pretrade",
        proposal=TradeProposal(
            instrument_id="ABC",
            asset_class=asset_class,
            side=Side.BUY,
            transaction_kind=transaction_kind,
            cash_funded=True,
        ),
        quantity=Decimal(quantity),
        quote_currency="USD",
        strategy_id="test-strategy",
        strategy_version="1.0",
        proposed_at=NOW,
        reference_price=Decimal("100"),
    )


def make_review(**changes):
    values = {
        "instrument_id": "ABC",
        "status": ReviewStatus.APPROVED,
        "reviewer": "TEST FIXTURE ONLY",
        "methodology": "TEST FIXTURE ONLY",
        "decision_reference": "TEST-ONLY-NOT-ADVISER-APPROVAL",
        "reviewed_at": NOW - timedelta(days=1),
        "expires_at": NOW + timedelta(days=30),
        "transaction_scope": "spot",
    }
    values.update(changes)
    return ShariahReview(**values)


def make_context(**changes):
    portfolio = PortfolioSnapshot(
        snapshot_id="pretrade-snapshot",
        captured_at=NOW,
        base_currency="USD",
        cash_balances=(CashBalance("USD", Decimal("1000")),),
        positions=(),
        equity=Decimal("1000"),
        gross_exposure=Decimal("0"),
        realized_pnl=Decimal("0"),
        unrealized_pnl=Decimal("0"),
    )
    values = {
        "portfolio": portfolio,
        "now": NOW,
        "market_data_status": MarketDataStatus.VALID,
        "market_data_timestamp": NOW - timedelta(minutes=5),
        "session_start_equity": Decimal("1000"),
        "peak_equity": Decimal("1000"),
    }
    values.update(changes)
    return RiskContext(**values)


def test_both_gates_must_pass_for_pretrade_approval():
    decision = evaluate_pretrade(
        make_intent(),
        make_review(),
        RiskEngine(),
        make_context(),
        decision_id="pretrade-001",
    )
    assert decision.allowed is True
    assert decision.compliance_decision.policy_checks_passed is True
    assert decision.risk_decision.outcome is RiskOutcome.APPROVED
    payload = decision.to_payload()
    assert payload["allowed"] is True
    assert payload["review"]["decision_reference"] == "TEST-ONLY-NOT-ADVISER-APPROVAL"
    assert payload["compliance"]["review_required"] is True


def test_missing_shariah_review_blocks_even_when_risk_passes():
    decision = evaluate_pretrade(
        make_intent(),
        None,
        RiskEngine(),
        make_context(),
        decision_id="pretrade-no-review",
    )
    assert decision.allowed is False
    assert decision.compliance_decision.code == "missing_shariah_review"
    assert decision.risk_decision.outcome is RiskOutcome.APPROVED
    assert decision.rejection_code == "missing_shariah_review"


def test_risk_rejection_blocks_otherwise_approved_shariah_review():
    decision = evaluate_pretrade(
        make_intent(quantity="5"),
        make_review(),
        RiskEngine(),
        make_context(),
        decision_id="pretrade-risk-block",
    )
    assert decision.compliance_decision.policy_checks_passed is True
    assert decision.risk_decision.outcome is RiskOutcome.REJECTED
    assert decision.allowed is False
    assert "max_instrument_allocation_exceeded" in decision.risk_decision.rejection_codes


def test_crypto_spot_passes_default_pretrade_gate_without_token_review():
    decision = evaluate_pretrade(
        make_intent(asset_class=AssetClass.CRYPTO),
        None,
        RiskEngine(),
        make_context(),
        decision_id="pretrade-crypto-spot",
    )
    assert decision.risk_decision.outcome is RiskOutcome.APPROVED
    assert decision.compliance_decision.policy_checks_passed is True
    assert decision.compliance_decision.review_required is False
    assert decision.allowed is True
    assert decision.to_payload()["review"] is None
    assert decision.to_payload()["compliance"]["review_required"] is False
    assert "not a fatwa" in decision.compliance_decision.explanation


def test_crypto_spot_review_can_be_required_by_configuration():
    decision = evaluate_pretrade(
        make_intent(asset_class=AssetClass.CRYPTO),
        None,
        RiskEngine(),
        make_context(),
        decision_id="pretrade-crypto-review-required",
        shariah_policy=ShariahPolicy(require_crypto_spot_review=True),
    )
    assert decision.compliance_decision.code == "missing_shariah_review"
    assert decision.allowed is False


def test_crypto_futures_remain_blocked_even_when_spot_is_enabled():
    decision = evaluate_pretrade(
        make_intent(
            asset_class=AssetClass.CRYPTO,
            transaction_kind=TransactionKind.FUTURE,
        ),
        None,
        RiskEngine(),
        make_context(),
        decision_id="pretrade-crypto-future",
    )
    assert decision.risk_decision.outcome is RiskOutcome.APPROVED
    assert decision.compliance_decision.code == "prohibited_transaction_structure"
    assert decision.allowed is False


def test_review_for_wrong_instrument_cannot_pass():
    decision = evaluate_pretrade(
        make_intent(),
        make_review(instrument_id="OTHER"),
        RiskEngine(),
        make_context(),
        decision_id="pretrade-wrong-review",
    )
    assert decision.compliance_decision.code == "review_scope_mismatch"
    assert decision.allowed is False


def test_expired_review_cannot_pass():
    decision = evaluate_pretrade(
        make_intent(),
        make_review(expires_at=NOW),
        RiskEngine(),
        make_context(),
        decision_id="pretrade-expired-review",
    )
    assert decision.compliance_decision.code == "expired_shariah_review"
    assert decision.allowed is False


def test_pretrade_record_cannot_claim_allowed_when_one_gate_rejects():
    risk = RiskDecision(
        decision_id="risk-blocked",
        intent_id="intent-pretrade",
        outcome=RiskOutcome.REJECTED,
        evaluated_at=NOW,
        policy_version="risk-test",
        applied_rules=("test_rule",),
        rejection_codes=("limit_exceeded",),
        explanation="Rejected in test.",
    )
    compliance = evaluate_pretrade(
        make_intent(),
        None,
        RiskEngine(),
        make_context(),
        decision_id="pretrade-blocked",
    ).compliance_decision
    with pytest.raises(ValueError, match="both Shariah and risk"):
        PreTradeDecision(
            decision_id="invalid-allowed",
            intent_id="intent-pretrade",
            evaluated_at=NOW,
            compliance_decision=compliance,
            risk_decision=risk,
            review=None,
            allowed=True,
            intent_fingerprint=order_intent_fingerprint(make_intent()),
        )


def test_pretrade_rejects_mismatched_risk_intent_and_timestamp():
    risk = RiskDecision(
        decision_id="risk-mismatch",
        intent_id="other-intent",
        outcome=RiskOutcome.APPROVED,
        evaluated_at=NOW,
        policy_version="risk-test",
        applied_rules=("test_rule",),
        rejection_codes=(),
        explanation="Approved in test.",
    )
    compliance = evaluate_pretrade(
        make_intent(),
        None,
        RiskEngine(),
        make_context(),
        decision_id="pretrade-mismatch",
    ).compliance_decision
    with pytest.raises(ValueError, match="intent_id"):
        PreTradeDecision(
            decision_id="pretrade-mismatch",
            intent_id="intent-pretrade",
            evaluated_at=NOW,
            compliance_decision=compliance,
            risk_decision=risk,
            review=None,
            allowed=False,
            intent_fingerprint=order_intent_fingerprint(make_intent()),
        )


def test_pretrade_payload_round_trips_account_evidence_binding():
    intent = make_intent()
    context = make_context()
    decision = evaluate_pretrade(
        intent,
        None,
        RiskEngine(),
        context,
        decision_id="pretrade-persisted-evidence",
        account_evidence_snapshot_id="snapshot-123",
        account_evidence_snapshot_hash="a" * 64,
    )

    restored = PreTradeDecision.from_payload(decision.to_payload())

    assert restored.to_payload() == decision.to_payload()
    assert restored.account_evidence_snapshot_id == "snapshot-123"
    assert restored.account_evidence_snapshot_hash == "a" * 64


def test_pretrade_payload_rejects_partial_or_malformed_evidence_binding():
    decision = evaluate_pretrade(
        make_intent(),
        None,
        RiskEngine(),
        make_context(),
        decision_id="pretrade-persisted-evidence-invalid",
        account_evidence_snapshot_id="snapshot-123",
        account_evidence_snapshot_hash="a" * 64,
    )
    payload = decision.to_payload()
    payload["account_evidence_snapshot_hash"] = "not-a-hash"
    with pytest.raises(ValueError, match="SHA-256"):
        PreTradeDecision.from_payload(payload)

    payload = decision.to_payload()
    payload["account_evidence_snapshot_hash"] = None
    with pytest.raises(ValueError, match="supplied together"):
        PreTradeDecision.from_payload(payload)
