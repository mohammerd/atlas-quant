from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import (
    AuditEvent,
    CashBalance,
    OrderIntent,
    PaperFill,
    PaperOrder,
    PaperOrderStatus,
    PortfolioSnapshot,
    Position,
    RiskDecision,
    RiskOutcome,
)

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


def make_proposal(**changes):
    values = {
        "instrument_id": "ABC",
        "asset_class": AssetClass.EQUITY,
        "side": Side.BUY,
        "transaction_kind": TransactionKind.SPOT,
        "cash_funded": True,
    }
    values.update(changes)
    return TradeProposal(**values)


def make_intent(**changes):
    values = {
        "intent_id": "intent-001",
        "proposal": make_proposal(),
        "quantity": Decimal("2"),
        "quote_currency": "USD",
        "strategy_id": "moving-average",
        "strategy_version": "1.0.0",
        "proposed_at": NOW,
        "reference_price": Decimal("100"),
        "signal_id": "signal-001",
    }
    values.update(changes)
    return OrderIntent(**values)


def test_order_intent_reuses_governance_trade_proposal():
    intent = make_intent()
    assert intent.proposal.instrument_id == "ABC"
    assert intent.proposal.transaction_kind is TransactionKind.SPOT
    assert intent.quantity == Decimal("2")


def test_order_intent_normalizes_timestamp_to_utc():
    offset_time = datetime.fromisoformat("2026-12-14T11:00:00+01:00")
    intent = make_intent(proposed_at=offset_time)
    assert intent.proposed_at == NOW


@pytest.mark.parametrize("quantity", [Decimal("0"), Decimal("-1")])
def test_order_intent_rejects_non_positive_quantity(quantity):
    with pytest.raises(ValueError, match="quantity"):
        make_intent(quantity=quantity)


def test_order_intent_rejects_binary_float_amounts():
    with pytest.raises(TypeError, match="Decimal"):
        make_intent(quantity=2.0)


def test_order_intent_rejects_naive_timestamp():
    with pytest.raises(ValueError, match="timezone-aware"):
        make_intent(proposed_at=datetime(2026, 12, 14, 10, 0))


def test_order_intent_rejects_blank_identity():
    with pytest.raises(ValueError, match="strategy_id"):
        make_intent(strategy_id=" ")


def test_accepted_order_must_not_contain_fills_or_rejection():
    order = PaperOrder("order-001", make_intent(), PaperOrderStatus.ACCEPTED, NOW, NOW)
    assert order.filled_quantity == 0
    assert order.rejection_code is None


def test_rejected_order_requires_reason():
    with pytest.raises(ValueError, match="rejection_code"):
        PaperOrder("order-002", make_intent(), PaperOrderStatus.REJECTED, NOW, NOW)


def test_rejected_order_cannot_have_fills():
    with pytest.raises(ValueError, match="cannot contain fills"):
        PaperOrder(
            "order-003",
            make_intent(),
            PaperOrderStatus.REJECTED,
            NOW,
            NOW,
            filled_quantity=Decimal("1"),
            rejection_code="risk_limit",
        )


def test_partial_order_requires_valid_quantity_and_average_price():
    order = PaperOrder(
        "order-004",
        make_intent(),
        PaperOrderStatus.PARTIALLY_FILLED,
        NOW,
        NOW + timedelta(seconds=1),
        filled_quantity=Decimal("1"),
        average_fill_price=Decimal("101"),
    )
    assert order.status is PaperOrderStatus.PARTIALLY_FILLED


def test_filled_order_must_match_requested_quantity():
    with pytest.raises(ValueError, match="full intent quantity"):
        PaperOrder(
            "order-005",
            make_intent(),
            PaperOrderStatus.FILLED,
            NOW,
            NOW,
            filled_quantity=Decimal("1"),
            average_fill_price=Decimal("101"),
        )


def test_cancelled_order_can_preserve_partial_fill_history():
    order = PaperOrder(
        "order-006",
        make_intent(),
        PaperOrderStatus.CANCELLED,
        NOW,
        NOW + timedelta(seconds=1),
        filled_quantity=Decimal("1"),
        average_fill_price=Decimal("101"),
    )
    assert order.filled_quantity == Decimal("1")


def test_fully_filled_order_cannot_be_cancelled():
    with pytest.raises(ValueError, match="fully filled order"):
        PaperOrder(
            "order-008",
            make_intent(),
            PaperOrderStatus.CANCELLED,
            NOW,
            NOW,
            filled_quantity=Decimal("2"),
            average_fill_price=Decimal("101"),
        )


def test_order_intent_rejects_invalid_transaction_kind():
    with pytest.raises(TypeError, match="TransactionKind"):
        make_intent(proposal=make_proposal(transaction_kind="not-a-transaction-kind"))


def test_order_updated_at_cannot_precede_submission():
    with pytest.raises(ValueError, match="earlier"):
        PaperOrder(
            "order-007",
            make_intent(),
            PaperOrderStatus.ACCEPTED,
            NOW + timedelta(seconds=1),
            NOW,
        )


def make_fill(**changes):
    values = {
        "fill_id": "fill-001",
        "order_id": "order-001",
        "intent_id": "intent-001",
        "instrument_id": "ABC",
        "side": Side.BUY,
        "quantity": Decimal("2"),
        "price": Decimal("101"),
        "quote_currency": "USD",
        "fee_amount": Decimal("0.20"),
        "fee_currency": "USD",
        "slippage_bps": Decimal("10"),
        "filled_at": NOW,
    }
    values.update(changes)
    return PaperFill(**values)


def test_fill_calculates_gross_notional_and_cash_debit():
    fill = make_fill()
    assert fill.gross_notional == Decimal("202")
    assert fill.total_cash_debit == Decimal("202.20")


def test_fill_requires_fee_in_quote_currency_for_v1():
    with pytest.raises(ValueError, match="quote_currency"):
        make_fill(fee_currency="EUR")


def test_fill_rejects_negative_fees_and_slippage():
    with pytest.raises(ValueError, match="fee_amount"):
        make_fill(fee_amount=Decimal("-0.01"))
    with pytest.raises(ValueError, match="slippage_bps"):
        make_fill(slippage_bps=Decimal("-1"))


def test_cash_balance_reserves_funds_without_negative_available_cash():
    cash = CashBalance("USD", Decimal("1000"), Decimal("250"))
    assert cash.available_amount == Decimal("750")


def test_cash_balance_cannot_reserve_more_than_settled_cash():
    with pytest.raises(ValueError, match="reserved_amount"):
        CashBalance("USD", Decimal("100"), Decimal("101"))


def make_position(**changes):
    values = {
        "instrument_id": "ABC",
        "asset_class": AssetClass.EQUITY,
        "quantity": Decimal("2"),
        "average_entry_price": Decimal("100"),
        "mark_price": Decimal("105"),
        "quote_currency": "USD",
        "marked_at": NOW,
    }
    values.update(changes)
    return Position(**values)


def test_position_exposes_cost_market_value_and_unrealized_pnl():
    position = make_position()
    assert position.cost_basis == Decimal("200")
    assert position.market_value == Decimal("210")
    assert position.unrealized_pnl == Decimal("10")


def test_position_is_long_only_and_requires_positive_mark():
    with pytest.raises(ValueError, match="quantity"):
        make_position(quantity=Decimal("-1"))
    with pytest.raises(ValueError, match="mark_price"):
        make_position(mark_price=Decimal("0"))


def make_snapshot(**changes):
    values = {
        "snapshot_id": "snapshot-001",
        "captured_at": NOW,
        "base_currency": "USD",
        "cash_balances": (CashBalance("USD", Decimal("800")),),
        "positions": (make_position(),),
        "equity": Decimal("1010"),
        "gross_exposure": Decimal("210"),
        "realized_pnl": Decimal("0"),
        "unrealized_pnl": Decimal("10"),
    }
    values.update(changes)
    return PortfolioSnapshot(**values)


def test_portfolio_snapshot_rejects_duplicate_cash_and_positions():
    with pytest.raises(ValueError, match="duplicate currencies"):
        make_snapshot(cash_balances=(
            CashBalance("USD", Decimal("10")),
            CashBalance("USD", Decimal("20")),
        ))
    with pytest.raises(ValueError, match="duplicate instruments"):
        make_snapshot(positions=(make_position(), make_position()))


def test_portfolio_snapshot_rejects_mutable_collections():
    with pytest.raises(TypeError, match="tuple"):
        make_snapshot(cash_balances=[CashBalance("USD", Decimal("1"))])


def test_portfolio_snapshot_rejects_negative_equity_or_exposure():
    with pytest.raises(ValueError, match="equity"):
        make_snapshot(equity=Decimal("-1"))
    with pytest.raises(ValueError, match="gross_exposure"):
        make_snapshot(gross_exposure=Decimal("-1"))


def test_risk_decision_records_approval_and_rejection_reasons():
    approved = RiskDecision(
        "risk-001", "intent-001", RiskOutcome.APPROVED, NOW, "risk-v1",
        ("cash_available", "max_position_size"), (), "All configured checks passed.",
    )
    rejected = RiskDecision(
        "risk-002", "intent-002", RiskOutcome.REJECTED, NOW, "risk-v1",
        ("cash_available",), ("insufficient_cash",), "Available cash is insufficient.",
    )
    assert approved.outcome is RiskOutcome.APPROVED
    assert rejected.rejection_codes == ("insufficient_cash",)


def test_risk_decision_rejected_requires_reason():
    with pytest.raises(ValueError, match="at least one"):
        RiskDecision(
            "risk-003", "intent-003", RiskOutcome.REJECTED, NOW, "risk-v1",
            (), (), "Rejected.",
        )


def test_audit_event_requires_json_object_payload():
    event = AuditEvent(
        "event-001", "paper_order", "order-001", "order_accepted",
        NOW, "atlas-system", "paper-simulator", '{"status":"accepted","attempt":1}',
    )
    assert event.occurred_at == NOW


@pytest.mark.parametrize("payload", ["not-json", "[]", "null", '{"value": NaN}'])
def test_audit_event_rejects_invalid_or_non_object_json(payload):
    with pytest.raises(ValueError, match="payload_json"):
        AuditEvent(
            "event-002", "paper_order", "order-002", "order_rejected",
            NOW, "atlas-system", "paper-simulator", payload,
        )


def test_audit_event_normalizes_utc_timestamp():
    event = AuditEvent(
        "event-003", "portfolio", "portfolio-001", "snapshot_created",
        NOW + timedelta(hours=1), "atlas-system", "paper-ledger", "{}",
    )
    assert event.occurred_at.tzinfo is UTC
