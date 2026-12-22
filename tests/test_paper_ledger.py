from datetime import UTC, datetime, timedelta
from decimal import Decimal
import sqlite3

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
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint
from atlas_quant.paper.ledger import (
    AccountNotFoundError,
    InsufficientCashError,
    InsufficientPositionError,
    LedgerError,
    LedgerIntegrityError,
    PaperLedger,
)

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def make_intent(
    *,
    side=Side.BUY,
    quantity="2",
    asset_class=AssetClass.EQUITY,
    **proposal_changes,
):
    proposal = TradeProposal(
        instrument_id="ABC",
        asset_class=asset_class,
        side=side,
        transaction_kind=TransactionKind.SPOT,
        cash_funded=True,
        ownership_confirmed=(side is Side.SELL),
        possession_confirmed=(side is Side.SELL),
        **proposal_changes,
    )
    return OrderIntent(
        intent_id=f"intent-{side.value}",
        proposal=proposal,
        quantity=Decimal(quantity),
        quote_currency="USD",
        strategy_id="test-strategy",
        strategy_version="1.0",
        proposed_at=NOW,
        reference_price=Decimal("100"),
    )


def make_order(
    *,
    side=Side.BUY,
    quantity="2",
    submitted_at=NOW,
    asset_class=AssetClass.EQUITY,
):
    intent = make_intent(side=side, quantity=quantity, asset_class=asset_class)
    return PaperOrder(
        order_id=f"order-{side.value}",
        intent=intent,
        status=PaperOrderStatus.PENDING_REVIEW,
        submitted_at=submitted_at,
        updated_at=submitted_at,
    )


def make_fill(
    *,
    fill_id="fill-001",
    order_id="order-buy",
    intent_id="intent-buy",
    instrument_id="ABC",
    side=Side.BUY,
    quantity="2",
    price="100",
    fee="0.20",
    at=NOW + timedelta(seconds=2),
):
    return PaperFill(
        fill_id=fill_id,
        order_id=order_id,
        intent_id=intent_id,
        instrument_id=instrument_id,
        side=side,
        quantity=Decimal(quantity),
        price=Decimal(price),
        quote_currency="USD",
        fee_amount=Decimal(fee),
        fee_currency="USD",
        slippage_bps=Decimal("5"),
        filled_at=at,
    )


def make_ledger(tmp_path):
    ledger = PaperLedger(tmp_path / "atlas-paper.sqlite3")
    ledger.create_account(
        "paper-account-001",
        base_currency="USD",
        opening_cash={"USD": Decimal("1000")},
        created_at=NOW,
    )
    return ledger


def make_gate_decision(
    order,
    *,
    allowed=True,
    evaluated_at=None,
    rejection_code=None,
    review_required=True,
):
    evaluated = evaluated_at or (order.updated_at + timedelta(seconds=1))
    review = (
        ShariahReview(
            instrument_id=order.intent.proposal.instrument_id,
            status=ReviewStatus.APPROVED if allowed else ReviewStatus.UNKNOWN,
            reviewer="TEST FIXTURE ONLY",
            methodology="TEST FIXTURE ONLY",
            decision_reference="TEST-ONLY-NOT-ADVISER-APPROVAL",
            reviewed_at=NOW - timedelta(days=1),
            expires_at=NOW + timedelta(days=30),
            transaction_scope="spot",
        )
        if review_required
        else None
    )
    compliance = ComplianceDecision(
        policy_checks_passed=allowed,
        code="policy_checks_passed" if allowed else (rejection_code or "missing_shariah_review"),
        explanation="Test fixture only; not a religious ruling.",
        policy_version="test-policy",
        review_required=review_required,
    )
    risk = RiskDecision(
        decision_id=f"risk-{order.intent.intent_id}",
        intent_id=order.intent.intent_id,
        outcome=RiskOutcome.APPROVED,
        evaluated_at=evaluated,
        policy_version="test-risk",
        applied_rules=("test_fixture_only",),
        rejection_codes=(),
        explanation="Test fixture only.",
    )
    return PreTradeDecision(
        decision_id=f"gate-{order.intent.intent_id}",
        intent_id=order.intent.intent_id,
        evaluated_at=evaluated,
        compliance_decision=compliance,
        risk_decision=risk,
        review=review,
        allowed=allowed,
        intent_fingerprint=order_intent_fingerprint(order.intent),
    )


def accept_order(ledger, order):
    ledger.record_order("paper-account-001", order)
    gate = make_gate_decision(order)
    ledger.record_pretrade_decision("paper-account-001", order.order_id, gate)
    accepted = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.ACCEPTED,
        submitted_at=order.submitted_at,
        updated_at=gate.evaluated_at + timedelta(seconds=1),
    )
    ledger.record_order("paper-account-001", accepted)
    return accepted


def test_create_account_is_idempotent_and_rejects_conflicting_reuse(tmp_path):
    ledger = make_ledger(tmp_path)
    assert ledger.create_account(
        "paper-account-001",
        base_currency="USD",
        opening_cash={"USD": Decimal("1000")},
        created_at=NOW + timedelta(hours=1),
    ) is False
    with pytest.raises(LedgerIntegrityError, match="different opening state"):
        ledger.create_account(
            "paper-account-001",
            base_currency="USD",
            opening_cash={"USD": Decimal("900")},
            created_at=NOW,
        )


def test_order_lifecycle_persists_and_rejects_invalid_transition(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    assert ledger.record_order("paper-account-001", order) is True
    assert ledger.record_order("paper-account-001", order) is False
    accepted = accept_order(ledger, order)
    assert ledger.get_order("paper-account-001", order.order_id) == accepted
    cancelled = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.CANCELLED,
        submitted_at=NOW,
        updated_at=NOW + timedelta(seconds=2),
    )
    assert ledger.record_order("paper-account-001", cancelled) is True
    with pytest.raises(LedgerError, match="invalid order transition"):
        ledger.record_order("paper-account-001", accepted)


def test_one_intent_cannot_be_submitted_as_two_orders(tmp_path):
    ledger = make_ledger(tmp_path)
    first = make_order()
    ledger.record_order("paper-account-001", first)
    second = PaperOrder(
        order_id="order-buy-duplicate",
        intent=first.intent,
        status=PaperOrderStatus.PENDING_REVIEW,
        submitted_at=NOW,
        updated_at=NOW,
    )
    with pytest.raises(LedgerIntegrityError, match="already exists for this intent_id"):
        ledger.record_order("paper-account-001", second)


def test_crypto_spot_order_can_be_accepted_without_per_token_review(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order(asset_class=AssetClass.CRYPTO)
    ledger.record_order("paper-account-001", order)

    gate = make_gate_decision(order, review_required=False)
    assert gate.review is None
    assert gate.compliance_decision.review_required is False
    assert ledger.record_pretrade_decision("paper-account-001", order.order_id, gate)
    assert not ledger.record_pretrade_decision("paper-account-001", order.order_id, gate)

    accepted = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.ACCEPTED,
        submitted_at=order.submitted_at,
        updated_at=gate.evaluated_at + timedelta(seconds=1),
    )
    ledger.record_order("paper-account-001", accepted)
    stored = ledger.get_order("paper-account-001", order.order_id)
    assert stored is not None
    assert stored.status is PaperOrderStatus.ACCEPTED


def test_order_cannot_be_accepted_without_a_pretrade_decision(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    ledger.record_order("paper-account-001", order)
    accepted = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.ACCEPTED,
        submitted_at=order.submitted_at,
        updated_at=NOW + timedelta(seconds=1),
    )
    with pytest.raises(LedgerError, match="pre-trade decision is required"):
        ledger.record_order("paper-account-001", accepted)


def test_blocked_pretrade_decision_rejects_order_and_preserves_reason(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    ledger.record_order("paper-account-001", order)
    gate = make_gate_decision(
        order,
        allowed=False,
        rejection_code="missing_shariah_review",
    )
    assert ledger.record_pretrade_decision("paper-account-001", order.order_id, gate)
    assert not ledger.record_pretrade_decision("paper-account-001", order.order_id, gate)

    accepted = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.ACCEPTED,
        submitted_at=order.submitted_at,
        updated_at=gate.evaluated_at + timedelta(seconds=1),
    )
    with pytest.raises(LedgerError, match="cannot be accepted"):
        ledger.record_order("paper-account-001", accepted)

    mismatched_rejection = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.REJECTED,
        submitted_at=order.submitted_at,
        updated_at=gate.evaluated_at + timedelta(seconds=1),
        rejection_code="different_reason",
    )
    with pytest.raises(LedgerIntegrityError, match="must match"):
        ledger.record_order("paper-account-001", mismatched_rejection)

    rejected = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.REJECTED,
        submitted_at=order.submitted_at,
        updated_at=gate.evaluated_at + timedelta(seconds=1),
        rejection_code="missing_shariah_review",
    )
    assert ledger.record_order("paper-account-001", rejected)
    assert ledger.get_order("paper-account-001", order.order_id) == rejected


def test_pretrade_decision_must_match_pending_order_intent(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    ledger.record_order("paper-account-001", order)
    other_order = make_order(side=Side.SELL)
    gate = make_gate_decision(other_order)
    with pytest.raises(LedgerIntegrityError, match="intent_id"):
        ledger.record_pretrade_decision("paper-account-001", order.order_id, gate)


def test_paper_ledger_rejects_same_id_with_modified_intent(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order(quantity="2")
    modified_order = make_order(quantity="3")
    ledger.record_order("paper-account-001", order)
    decision = make_gate_decision(modified_order)

    with pytest.raises(LedgerIntegrityError, match="fingerprint"):
        ledger.record_pretrade_decision("paper-account-001", order.order_id, decision)


def test_order_decision_cannot_be_backdated_before_pretrade_evaluation(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    ledger.record_order("paper-account-001", order)
    gate = make_gate_decision(order)
    ledger.record_pretrade_decision("paper-account-001", order.order_id, gate)
    backdated = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.ACCEPTED,
        submitted_at=order.submitted_at,
        updated_at=gate.evaluated_at - timedelta(microseconds=1),
    )
    with pytest.raises(LedgerError, match="cannot precede pre-trade evaluation"):
        ledger.record_order("paper-account-001", backdated)


def test_new_order_must_start_pending_review(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    accepted = PaperOrder(
        order_id=order.order_id,
        intent=order.intent,
        status=PaperOrderStatus.ACCEPTED,
        submitted_at=NOW,
        updated_at=NOW + timedelta(seconds=1),
    )
    with pytest.raises(LedgerError, match="begin in pending_review"):
        ledger.record_order("paper-account-001", accepted)


def test_buy_fill_updates_cash_position_and_order_atomically(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    accepted = accept_order(ledger, order)
    fill = make_fill()
    assert ledger.apply_fill("paper-account-001", fill) is True
    assert ledger.get_cash_balances("paper-account-001")[0].settled_amount == Decimal("799.80")
    position = ledger.get_positions("paper-account-001")[0]
    assert position.quantity == Decimal("2")
    assert position.average_entry_price == Decimal("100.1")
    updated = ledger.get_order("paper-account-001", order.order_id)
    assert updated is not None
    assert updated.status is PaperOrderStatus.FILLED
    assert updated.filled_quantity == Decimal("2")
    assert updated.average_fill_price == Decimal("100")
    assert len(ledger.get_fills("paper-account-001")) == 1
    assert accepted.status is PaperOrderStatus.ACCEPTED


def test_duplicate_fill_is_idempotent_and_does_not_double_book(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    fill = make_fill()
    assert ledger.apply_fill("paper-account-001", fill) is True
    assert ledger.apply_fill("paper-account-001", fill) is False
    assert ledger.get_cash_balances("paper-account-001")[0].settled_amount == Decimal("799.80")
    assert ledger.get_positions("paper-account-001")[0].quantity == Decimal("2")


def test_conflicting_duplicate_fill_is_rejected(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    ledger.apply_fill("paper-account-001", make_fill())
    conflicting = make_fill(price="99")
    with pytest.raises(LedgerIntegrityError, match="different fill data"):
        ledger.apply_fill("paper-account-001", conflicting)


def test_insufficient_cash_rolls_back_fill_and_order_state(tmp_path):
    ledger = PaperLedger(tmp_path / "empty-cash.sqlite3")
    ledger.create_account(
        "paper-account-001",
        base_currency="USD",
        opening_cash={"USD": Decimal("100")},
        created_at=NOW,
    )
    accept_order(ledger, make_order())
    with pytest.raises(InsufficientCashError):
        ledger.apply_fill("paper-account-001", make_fill())
    assert ledger.get_fills("paper-account-001") == ()
    assert ledger.get_positions("paper-account-001") == ()
    assert ledger.get_cash_balances("paper-account-001")[0].settled_amount == Decimal("100")
    assert ledger.get_order("paper-account-001", "order-buy").status is PaperOrderStatus.ACCEPTED


def test_sell_fill_checks_owned_quantity_and_calculates_realized_pnl(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    ledger.apply_fill("paper-account-001", make_fill())

    sell_order = make_order(
        side=Side.SELL, quantity="1", submitted_at=NOW + timedelta(seconds=3)
    )
    accept_order(ledger, sell_order)
    sell_fill = make_fill(
        fill_id="fill-sell-001",
        order_id="order-sell",
        intent_id="intent-sell",
        side=Side.SELL,
        quantity="1",
        price="110",
        fee="0.10",
        at=NOW + timedelta(seconds=5),
    )
    assert ledger.apply_fill("paper-account-001", sell_fill) is True
    position = ledger.get_positions("paper-account-001")[0]
    assert position.quantity == Decimal("1")
    assert position.average_entry_price == Decimal("100.1")
    cash = ledger.get_cash_balances("paper-account-001")[0]
    assert cash.settled_amount == Decimal("909.70")
    snapshot = ledger.get_portfolio_snapshot(
        "paper-account-001",
        snapshot_id="snapshot-1",
        captured_at=NOW + timedelta(seconds=6),
    )
    assert snapshot.realized_pnl == Decimal("9.80")
    assert snapshot.unrealized_pnl == Decimal("9.90")
    assert snapshot.equity == Decimal("1019.70")


def test_oversell_is_rejected_without_mutating_ledger(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    ledger.apply_fill("paper-account-001", make_fill())
    sell_order = make_order(
        side=Side.SELL, quantity="3", submitted_at=NOW + timedelta(seconds=3)
    )
    accept_order(ledger, sell_order)
    oversell = make_fill(
        fill_id="fill-oversell",
        order_id="order-sell",
        intent_id="intent-sell",
        side=Side.SELL,
        quantity="3",
        at=NOW + timedelta(seconds=5),
    )
    with pytest.raises(InsufficientPositionError):
        ledger.apply_fill("paper-account-001", oversell)
    assert len(ledger.get_fills("paper-account-001")) == 1
    assert ledger.get_positions("paper-account-001")[0].quantity == Decimal("2")


def test_partial_fills_use_weighted_average_price_and_then_complete(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order(quantity="3")
    accept_order(ledger, order)
    first = make_fill(
        fill_id="fill-part-1", quantity="1", price="100",
        fee="0.10", at=NOW + timedelta(seconds=2),
    )
    second = make_fill(
        fill_id="fill-part-2", quantity="2", price="102",
        fee="0.20", at=NOW + timedelta(seconds=3),
    )
    assert ledger.apply_fill("paper-account-001", first) is True
    partial = ledger.get_order("paper-account-001", order.order_id)
    assert partial is not None and partial.status is PaperOrderStatus.PARTIALLY_FILLED
    assert partial.average_fill_price == Decimal("100")
    assert ledger.apply_fill("paper-account-001", second) is True
    completed = ledger.get_order("paper-account-001", order.order_id)
    assert completed is not None and completed.status is PaperOrderStatus.FILLED
    assert completed.average_fill_price == Decimal("101.3333333333333333333333333")
    assert ledger.get_positions("paper-account-001")[0].quantity == Decimal("3")


def test_fill_must_match_its_order_intent(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    wrong_fill = make_fill(instrument_id="OTHER")
    with pytest.raises(LedgerIntegrityError, match="instrument"):
        ledger.apply_fill("paper-account-001", wrong_fill)
    assert ledger.get_fills("paper-account-001") == ()


def test_fill_cannot_precede_order_acceptance(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    stale_fill = make_fill(at=NOW)
    with pytest.raises(LedgerError, match="timestamp"):
        ledger.apply_fill("paper-account-001", stale_fill)


def test_position_mark_changes_valuation_not_cash_or_fill_count(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    ledger.apply_fill("paper-account-001", make_fill())
    assert ledger.mark_to_market(
        "paper-account-001",
        "ABC",
        price=Decimal("105"),
        marked_at=NOW + timedelta(seconds=3),
    )
    snapshot = ledger.get_portfolio_snapshot(
        "paper-account-001",
        snapshot_id="marked-snapshot",
        captured_at=NOW + timedelta(seconds=4),
    )
    assert snapshot.equity == Decimal("1009.80")
    assert snapshot.unrealized_pnl == Decimal("9.8")
    assert ledger.get_cash_balances("paper-account-001")[0].settled_amount == Decimal("799.80")
    assert len(ledger.get_fills("paper-account-001")) == 1


def test_mark_to_market_is_idempotent_for_same_timestamp_and_price(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    ledger.apply_fill("paper-account-001", make_fill())
    at = NOW + timedelta(seconds=3)
    assert ledger.mark_to_market("paper-account-001", "ABC", price=Decimal("105"), marked_at=at)
    assert not ledger.mark_to_market("paper-account-001", "ABC", price=Decimal("105"), marked_at=at)
    with pytest.raises(LedgerIntegrityError, match="reused"):
        ledger.mark_to_market("paper-account-001", "ABC", price=Decimal("106"), marked_at=at)


def test_snapshot_cannot_be_backdated_before_latest_ledger_event(tmp_path):
    ledger = make_ledger(tmp_path)
    with pytest.raises(LedgerError, match="cannot precede"):
        ledger.get_portfolio_snapshot(
            "paper-account-001",
            snapshot_id="backdated",
            captured_at=NOW - timedelta(seconds=1),
        )


def test_order_events_cannot_be_appended_with_backdated_timestamps(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    ledger.apply_fill("paper-account-001", make_fill())
    ledger.mark_to_market(
        "paper-account-001",
        "ABC",
        price=Decimal("105"),
        marked_at=NOW + timedelta(seconds=4),
    )

    late_order = make_order(side=Side.SELL, quantity="1")
    backdated = PaperOrder(
        order_id=late_order.order_id,
        intent=late_order.intent,
        status=PaperOrderStatus.PENDING_REVIEW,
        submitted_at=NOW + timedelta(seconds=3),
        updated_at=NOW + timedelta(seconds=3),
    )
    with pytest.raises(LedgerError, match="audit event timestamp"):
        ledger.record_order("paper-account-001", backdated)
    assert ledger.get_order("paper-account-001", late_order.order_id) is None


def test_portfolio_snapshot_requires_explicit_fx_conversion(tmp_path):
    ledger = PaperLedger(tmp_path / "multi-currency.sqlite3")
    ledger.create_account(
        "paper-account-001",
        base_currency="USD",
        opening_cash={"USD": Decimal("100"), "EUR": Decimal("100")},
        created_at=NOW,
    )
    with pytest.raises(ValueError, match="explicit EUR-to-USD"):
        ledger.get_portfolio_snapshot(
            "paper-account-001",
            snapshot_id="snapshot-fx",
            captured_at=NOW,
        )
    snapshot = ledger.get_portfolio_snapshot(
        "paper-account-001",
        snapshot_id="snapshot-fx",
        captured_at=NOW,
        fx_rates={"EUR": Decimal("1.1")},
    )
    assert snapshot.equity == Decimal("210")


def test_audit_hash_chain_verifies_and_contains_fill_events(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    ledger.apply_fill("paper-account-001", make_fill())
    assert ledger.verify_audit_chain("paper-account-001") is True


def test_pretrade_decisions_are_append_only(tmp_path):
    ledger = make_ledger(tmp_path)
    order = make_order()
    ledger.record_order("paper-account-001", order)
    gate = make_gate_decision(order)
    ledger.record_pretrade_decision("paper-account-001", order.order_id, gate)
    connection = sqlite3.connect(ledger.database_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE pretrade_decisions SET payload_json = '{}' WHERE order_id = 'order-buy'"
            )
    finally:
        connection.close()


def test_fills_and_audit_events_are_append_only(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    ledger.apply_fill("paper-account-001", make_fill())
    connection = sqlite3.connect(ledger.database_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE fills SET payload_json = '{}' WHERE fill_id = 'fill-001'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE audit_events SET payload_json = '{}' WHERE event_type = 'paper_fill_applied'"
            )
    finally:
        connection.close()


def test_audit_chain_detects_tampering_after_trigger_removal(tmp_path):
    ledger = make_ledger(tmp_path)
    accept_order(ledger, make_order())
    connection = sqlite3.connect(ledger.database_path)
    try:
        connection.execute("DROP TRIGGER audit_events_no_update")
        connection.execute(
            "UPDATE audit_events SET payload_json = '{}' WHERE event_type = 'order_submitted'"
        )
        connection.commit()
    finally:
        connection.close()
    assert ledger.verify_audit_chain("paper-account-001") is False


def test_unknown_account_fails_clearly(tmp_path):
    ledger = PaperLedger(tmp_path / "unknown.sqlite3")
    with pytest.raises(AccountNotFoundError, match="not found"):
        ledger.get_cash_balances("missing-account")
