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
    OrderIntent,
    PaperFill,
    PaperOrder,
    PaperOrderStatus,
    RiskDecision,
    RiskOutcome,
)
from atlas_quant.paper.ledger import InsufficientCashError, LedgerError, PaperLedger
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)


def make_order(order_id: str = "reserve-order") -> PaperOrder:
    proposal = TradeProposal(
        instrument_id="RESERVE-TEST",
        asset_class=AssetClass.EQUITY,
        side=Side.BUY,
        transaction_kind=TransactionKind.SPOT,
        cash_funded=True,
    )
    intent = OrderIntent(
        intent_id=f"{order_id}-intent",
        proposal=proposal,
        quantity=Decimal("2"),
        quote_currency="USD",
        strategy_id="reservation-test",
        strategy_version="1.0",
        proposed_at=NOW + timedelta(seconds=1),
        reference_price=Decimal("100"),
    )
    return PaperOrder(
        order_id=order_id,
        intent=intent,
        status=PaperOrderStatus.PENDING_REVIEW,
        submitted_at=NOW + timedelta(seconds=1),
        updated_at=NOW + timedelta(seconds=1),
    )


def make_decision(order: PaperOrder) -> PreTradeDecision:
    evaluated_at = NOW + timedelta(seconds=2)
    review = ShariahReview(
        instrument_id=order.intent.proposal.instrument_id,
        status=ReviewStatus.APPROVED,
        reviewer="TEST FIXTURE ONLY",
        methodology="test fixture",
        decision_reference="TEST-ONLY-NOT-ADVISER-APPROVAL",
        reviewed_at=NOW,
        expires_at=NOW + timedelta(days=1),
        transaction_scope="spot",
    )
    compliance = ComplianceDecision(
        policy_checks_passed=True,
        code="policy_checks_passed",
        explanation="Test fixture only.",
        policy_version="test-policy",
        review_required=True,
    )
    risk = RiskDecision(
        decision_id=f"{order.intent.intent_id}-risk",
        intent_id=order.intent.intent_id,
        outcome=RiskOutcome.APPROVED,
        evaluated_at=evaluated_at,
        policy_version="test-risk",
        applied_rules=("test_fixture",),
        rejection_codes=(),
        explanation="Test fixture only.",
    )
    return PreTradeDecision(
        decision_id=f"{order.intent.intent_id}-gate",
        intent_id=order.intent.intent_id,
        evaluated_at=evaluated_at,
        compliance_decision=compliance,
        risk_decision=risk,
        review=review,
        allowed=True,
        intent_fingerprint=order_intent_fingerprint(order.intent),
    )


def prepare_accepted_order(ledger: PaperLedger, order: PaperOrder) -> None:
    ledger.record_order("reservation-account", order)
    decision = make_decision(order)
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


def make_fill(
    order: PaperOrder,
    *,
    fill_id: str = "reservation-fill",
    price: str = "100",
) -> PaperFill:
    return PaperFill(
        fill_id=fill_id,
        order_id=order.order_id,
        intent_id=order.intent.intent_id,
        instrument_id=order.intent.proposal.instrument_id,
        side=Side.BUY,
        quantity=Decimal("2"),
        price=Decimal(price),
        quote_currency="USD",
        fee_amount=Decimal("0.20"),
        fee_currency="USD",
        slippage_bps=Decimal("5"),
        filled_at=NOW + timedelta(seconds=3),
    )


def make_ledger(tmp_path) -> PaperLedger:
    ledger = PaperLedger(tmp_path / "reservations.sqlite3")
    ledger.create_account(
        "reservation-account",
        base_currency="USD",
        opening_cash={"USD": Decimal("1000")},
        created_at=NOW,
    )
    return ledger


def test_reservation_requires_an_allowed_pretrade_decision(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    ledger.record_order("reservation-account", order)

    with pytest.raises(LedgerError, match="allowed pre-trade decision"):
        ledger.reserve_cash(
            "reservation-account",
            order.order_id,
            currency="USD",
            amount=Decimal("201"),
            reserved_at=NOW + timedelta(seconds=2),
        )


def test_cash_reservation_is_idempotent_and_released_on_cancel(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    prepare_accepted_order(ledger, order)

    assert ledger.reserve_cash(
        "reservation-account",
        order.order_id,
        currency="USD",
        amount=Decimal("201"),
        reserved_at=NOW + timedelta(seconds=2),
    )
    assert not ledger.reserve_cash(
        "reservation-account",
        order.order_id,
        currency="USD",
        amount=Decimal("201"),
        reserved_at=NOW + timedelta(seconds=2),
    )
    balance = ledger.get_cash_balances("reservation-account")[0]
    assert balance.settled_amount == Decimal("1000")
    assert balance.reserved_amount == Decimal("201")
    assert balance.available_amount == Decimal("799")

    cancelled = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.CANCELLED,
        submitted_at=order.submitted_at,
        updated_at=NOW + timedelta(seconds=4),
    )
    assert ledger.record_order("reservation-account", cancelled)
    balance = ledger.get_cash_balances("reservation-account")[0]
    assert balance.reserved_amount == Decimal("0")
    assert balance.available_amount == Decimal("1000")
    assert ledger.verify_audit_chain("reservation-account")


def test_fill_consumes_reservation_atomically_and_replay_is_idempotent(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    prepare_accepted_order(ledger, order)
    ledger.reserve_cash(
        "reservation-account",
        order.order_id,
        currency="USD",
        amount=Decimal("201"),
        reserved_at=NOW + timedelta(seconds=2),
    )

    fill = make_fill(order)
    assert ledger.apply_fill("reservation-account", fill)
    assert not ledger.apply_fill("reservation-account", fill)
    balance = ledger.get_cash_balances("reservation-account")[0]
    assert balance.settled_amount == Decimal("799.80")
    assert balance.reserved_amount == Decimal("0")
    assert len(ledger.get_fills("reservation-account")) == 1
    assert ledger.verify_audit_chain("reservation-account")


def test_fill_cannot_exceed_its_cash_reservation(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    prepare_accepted_order(ledger, order)
    ledger.reserve_cash(
        "reservation-account",
        order.order_id,
        currency="USD",
        amount=Decimal("201"),
        reserved_at=NOW + timedelta(seconds=2),
    )

    with pytest.raises(InsufficientCashError, match="exceeds its reserved"):
        ledger.apply_fill("reservation-account", make_fill(order, price="101"))

    balance = ledger.get_cash_balances("reservation-account")[0]
    assert balance.settled_amount == Decimal("1000")
    assert balance.reserved_amount == Decimal("201")
    assert ledger.get_positions("reservation-account") == ()
    assert ledger.get_fills("reservation-account") == ()
    assert ledger.verify_audit_chain("reservation-account")
