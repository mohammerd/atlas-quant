from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import (
    ComplianceDecision,
    ReviewStatus,
    ShariahReview,
    Side,
    TradeProposal,
    TransactionKind,
)
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import (
    CashBalance,
    OrderIntent,
    PaperFill,
    PaperOrder,
    PaperOrderStatus,
    RiskDecision,
    RiskOutcome,
)
from atlas_quant.paper.ledger import InsufficientCashError, LedgerError, PaperLedger
from atlas_quant.paper.pretrade import PreTradeDecision

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)


def order_fixture():
    proposal = TradeProposal(
        instrument_id="RESERVE-TEST",
        asset_class=AssetClass.EQUITY,
        side=Side.BUY,
        transaction_kind=TransactionKind.SPOT,
        cash_funded=True,
    )
    intent = OrderIntent(
        intent_id="reserve-intent",
        proposal=proposal,
        quantity=Decimal("2"),
        quote_currency="USD",
        strategy_id="reservation-test",
        strategy_version="1.0",
        proposed_at=NOW + timedelta(seconds=1),
        reference_price=Decimal("100"),
    )
    return PaperOrder(
        order_id="reserve-order",
        intent=intent,
        status=PaperOrderStatus.PENDING_REVIEW,
        submitted_at=NOW + timedelta(seconds=1),
        updated_at=NOW + timedelta(seconds=1),
    )


def allowed_decision(order):
    evaluated = NOW + timedelta(seconds=2)
    review = ShariahReview(
        instrument_id=order.intent.proposal.instrument_id,
        status=ReviewStatus.APPROVED,
        reviewer="TEST FIXTURE ONLY",
        methodology="test fixture",
        decision_reference="TEST-ONLY",
        reviewed_at=NOW,
        expires_at=NOW + timedelta(days=1),
        transaction_scope="spot",
    )
    compliance = ComplianceDecision(
        policy_checks_passed=True,
        code="policy_checks_passed",
        explanation="Test fixture.",
        policy_version="test",
        review_required=True,
    )
    risk = RiskDecision(
        decision_id="reserve-risk",
        intent_id=order.intent.intent_id,
        outcome=RiskOutcome.APPROVED,
        evaluated_at=evaluated,
        policy_version="test",
        applied_rules=("test_fixture",),
        rejection_codes=(),
        explanation="Test fixture.",
    )
    return PreTradeDecision(
        decision_id="reserve-gate",
        intent_id=order.intent.intent_id,
        evaluated_at=evaluated,
        compliance_decision=compliance,
        risk_decision=risk,
        review=review,
        allowed=True,
    )


def prepared_ledger(tmp_path):
    ledger = PaperLedger(tmp_path / "reservation.sqlite3")
    ledger.create_account(
        "reservation-account",
        base_currency="USD",
        opening_cash={"USD": Decimal("1000")},
        created_at=NOW,
    )
    order = order_fixture()
    ledger.record_order("reservation-account", order)
    decision = allowed_decision(order)
    ledger.record_pretrade_decision("reservation-account", order.order_id, decision)
    ledger.record_order(
        "reservation-account",
        PaperOrder(
            order_id=order.order_id,
            intent=order.intent,
            status=PaperOrderStatus.ACCEPTED,
            submitted_at=order.submitted_at,
            updated_at=decision.evaluated_at,
        ),
    )
    return ledger, order


def test_reservation_requires_an_allowed_pretrade_decision(tmp_path):
    ledger = PaperLedger(tmp_path / "no-gate.sqlite3")
    ledger.create_account(
        "reservation-account",
        base_currency="USD",
        opening_cash={"USD": Decimal("1000")},
        created_at=NOW,
    )
    order = order_fixture()
    ledger.record_order("reservation-account", order)
    with pytest.raises(LedgerError, match="allowed pre-trade decision"):
        ledger.reserve_cash(
            "reservation-account",
            order.order_id,
            currency="USD",
            amount=Decimal("201"),
            reserved_at=NOW + timedelta(seconds=2),
        )


def test_reservation_is_idempotent_and_cancellation_releases_it(tmp_path):
    ledger, order = prepared_ledger(tmp_path)
    assert ledger.reserve_cash(
        "reservation-account", order.order_id, currency="USD",
        amount=Decimal("201"), reserved_at=NOW + timedelta(seconds=2),
    )
    assert not ledger.reserve_cash(
        "reservation-account", order.order_id, currency="USD",
        amount=Decimal("201"), reserved_at=NOW + timedelta(seconds=2),
    )
    balance = ledger.get_cash_balances("reservation-account")[0]
    assert balance == CashBalance("USD", Decimal("1000"), Decimal("201"))

    cancelled = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.CANCELLED,
        submitted_at=order.submitted_at,
        updated_at=NOW + timedelta(seconds=4),
    )
    assert ledger.record_order("reservation-account", cancelled)
    balance = ledger.get_cash_balances("reservation-account")[0]
    assert balance.available_amount == Decimal("1000")
    assert balance.reserved_amount == Decimal("0")
    assert ledger.verify_audit_chain("reservation-account")


def test_fill_consumes_reservation_and_rejects_cost_overrun_atomically(tmp_path):
    ledger, order = prepared_ledger(tmp_path)
    ledger.reserve_cash(
        "reservation-account", order.order_id, currency="USD",
        amount=Decimal("201"), reserved_at=NOW + timedelta(seconds=2),
    )
    fill = PaperFill(
        fill_id="reserve-fill",
        order_id=order.order_id,
        intent_id=order.intent.intent_id,
        instrument_id=order.intent.proposal.instrument_id,
        side=Side.BUY,
        quantity=Decimal("2"),
        price=Decimal("100"),
        quote_currency="USD",
        fee_amount=Decimal("0.20"),
        fee_currency="USD",
        slippage_bps=Decimal("5"),
        filled_at=NOW + timedelta(seconds=3),
    )
    assert ledger.apply_fill("reservation-account", fill)
    assert not ledger.apply_fill("reservation-account", fill)
    balance = ledger.get_cash_balances("reservation-account")[0]
    assert balance.settled_amount == Decimal("799.80")
    assert balance.reserved_amount == Decimal("0")
    assert ledger.verify_audit_chain("reservation-account")

    other, other_order = prepared_ledger(tmp_path / "overrun")
    other.reserve_cash(
        "reservation-account", other_order.order_id, currency="USD",
        amount=Decimal("201"), reserved_at=NOW + timedelta(seconds=2),
    )
    too_expensive = PaperFill(
        fill_id="reserve-overrun",
        order_id=other_order.order_id,
        intent_id=other_order.intent.intent_id,
        instrument_id=other_order.intent.proposal.instrument_id,
        side=Side.BUY,
        quantity=Decimal("2"),
        price=Decimal("101"),
        quote_currency="USD",
        fee_amount=Decimal("0.20"),
        fee_currency="USD",
        slippage_bps=Decimal("5"),
        filled_at=NOW + timedelta(seconds=3),
    )
    with pytest.raises(InsufficientCashError, match="exceeds its reserved"):
        other.apply_fill("reservation-account", too_expensive)
    balance = other.get_cash_balances("reservation-account")[0]
    assert balance.settled_amount == Decimal("1000")
    assert balance.reserved_amount == Decimal("201")
    assert other.get_positions("reservation-account") == ()
    assert other.get_fills("reservation-account") == ()
