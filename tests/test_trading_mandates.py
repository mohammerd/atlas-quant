from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import (
    ComplianceDecision,
    Side,
    TransactionKind,
)
from atlas_quant.execution.contracts import ExecutionRequest, OrderType
from atlas_quant.execution.mandates import (
    MandateAccountSnapshot,
    TradingMandate,
    authorize_mandated_order,
)
from atlas_quant.paper.contracts import OrderIntent, RiskDecision, RiskOutcome, TradeProposal
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint
from atlas_quant.models import AssetClass

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
WORKSPACE = "workspace-1"


def mandate(**overrides):
    values = {
        "mandate_id": "mandate-1",
        "workspace_id": WORKSPACE,
        "strategy_id": "moving-average",
        "strategy_version": "1.0",
        "instrument_ids": ("BTC/USDT",),
        "allowed_sides": (Side.BUY, Side.SELL),
        "allowed_order_types": (OrderType.MARKET,),
        "allowed_time_in_force": ("GTC",),
        "quote_currency": "USDT",
        "max_order_notional": Decimal("500"),
        "max_position_notional": Decimal("1000"),
        "max_gross_exposure": Decimal("1500"),
        "max_daily_loss": Decimal("100"),
        "max_slippage_bps": Decimal("100"),
        "max_orders_per_day": 10,
        "max_market_data_age_seconds": 30,
        "max_pretrade_age_seconds": 60,
        "valid_from": NOW - timedelta(minutes=1),
        "expires_at": NOW + timedelta(days=1),
        "approved_by": "operator-1",
        "approved_at": NOW - timedelta(seconds=30),
    }
    values.update(overrides)
    return TradingMandate(**values)


def request(side=Side.BUY, *, price=Decimal("100"), quantity=Decimal("2")):
    intent = OrderIntent(
        intent_id="intent-1",
        proposal=TradeProposal(
            instrument_id="BTC/USDT",
            asset_class=AssetClass.CRYPTO,
            side=side,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
            ownership_confirmed=side is Side.SELL,
        ),
        quantity=quantity,
        quote_currency="USDT",
        strategy_id="moving-average",
        strategy_version="1.0",
        proposed_at=NOW,
        reference_price=price,
        signal_id="signal-1",
    )
    return ExecutionRequest(intent, order_type=OrderType.MARKET)


def pretrade(order_request, *, allowed=True, evaluated_at=NOW):
    intent = order_request.intent
    compliance = ComplianceDecision(
        policy_checks_passed=True,
        code="approved",
        explanation="test approval",
        policy_version="test-v1",
        review_required=False,
    )
    risk = RiskDecision(
        decision_id="risk-1",
        intent_id=intent.intent_id,
        outcome=RiskOutcome.APPROVED if allowed else RiskOutcome.REJECTED,
        evaluated_at=evaluated_at,
        policy_version="test-v1",
        applied_rules=("test-limit",),
        rejection_codes=() if allowed else ("TEST_BLOCK",),
        explanation="test",
    )
    return PreTradeDecision(
        decision_id="pretrade-1",
        intent_id=intent.intent_id,
        evaluated_at=evaluated_at,
        compliance_decision=compliance,
        risk_decision=risk,
        review=None,
        allowed=allowed,
        intent_fingerprint=order_intent_fingerprint(intent),
    )


def snapshot(**overrides):
    values = {
        "quote_currency": "USDT",
        "current_price": Decimal("100"),
        "market_data_at": NOW - timedelta(seconds=5),
        "available_quote_balance": Decimal("1000"),
        "current_position_notional": Decimal("100"),
        "current_gross_exposure": Decimal("200"),
        "daily_loss": Decimal("10"),
        "orders_today": 1,
    }
    values.update(overrides)
    return MandateAccountSnapshot(**values)


def test_mandate_authorizes_order_inside_all_deterministic_limits():
    order = request()
    result = authorize_mandated_order(
        mandate(), order, pretrade(order), snapshot(),
        workspace_id=WORKSPACE, now=NOW,
    )

    assert result.allowed
    assert result.rejection_codes == ()
    assert result.order_notional == Decimal("200")
    assert result.estimated_slippage_bps == 0
    assert len(result.mandate_fingerprint) == 64


def test_mandate_rejects_strategy_instrument_and_quote_mismatches():
    order = request()
    wrong_strategy = OrderIntent(
        intent_id=order.intent.intent_id,
        proposal=order.intent.proposal,
        quantity=order.intent.quantity,
        quote_currency="USDT",
        strategy_id="other-strategy",
        strategy_version="1.0",
        proposed_at=NOW,
        reference_price=Decimal("100"),
        signal_id="signal-1",
    )
    wrong_request = ExecutionRequest(wrong_strategy)
    result = authorize_mandated_order(
        mandate(), wrong_request, pretrade(wrong_request), snapshot(),
        workspace_id=WORKSPACE, now=NOW,
    )
    assert not result.allowed
    assert "STRATEGY_MISMATCH" in result.rejection_codes


def test_mandate_rejects_stale_prices_price_deviation_and_blocked_pretrade():
    order = request()
    result = authorize_mandated_order(
        mandate(max_slippage_bps=Decimal("25")),
        order,
        pretrade(order, allowed=False),
        snapshot(
            current_price=Decimal("101"),
            market_data_at=NOW - timedelta(minutes=5),
        ),
        workspace_id=WORKSPACE,
        now=NOW,
    )
    assert not result.allowed
    assert "PRETRADE_BLOCKED" in result.rejection_codes
    assert "MARKET_DATA_STALE" in result.rejection_codes
    assert "PRICE_DEVIATION_EXCEEDED" in result.rejection_codes


def test_mandate_rejects_exposure_daily_loss_and_order_count_limits():
    order = request(quantity=Decimal("5"))
    result = authorize_mandated_order(
        mandate(
            max_order_notional=Decimal("400"),
            max_position_notional=Decimal("250"),
            max_gross_exposure=Decimal("300"),
            max_daily_loss=Decimal("50"),
            max_orders_per_day=2,
        ),
        order,
        pretrade(order),
        snapshot(
            daily_loss=Decimal("50"),
            orders_today=2,
        ),
        workspace_id=WORKSPACE,
        now=NOW,
    )
    assert not result.allowed
    assert "MAX_ORDER_NOTIONAL_EXCEEDED" in result.rejection_codes
    assert "MAX_POSITION_NOTIONAL_EXCEEDED" in result.rejection_codes
    assert "MAX_GROSS_EXPOSURE_EXCEEDED" in result.rejection_codes
    assert "DAILY_LOSS_LIMIT_REACHED" in result.rejection_codes
    assert "DAILY_ORDER_LIMIT_REACHED" in result.rejection_codes


@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
def test_mandate_blocks_orders_when_daily_history_is_unavailable(side):
    order = request(side=side)
    result = authorize_mandated_order(
        mandate(),
        order,
        pretrade(order),
        snapshot(
            daily_loss=None,
            orders_today=None,
            current_position_notional=Decimal("300"),
            available_position_notional=Decimal("300"),
        ),
        workspace_id=WORKSPACE,
        now=NOW,
    )

    assert not result.allowed
    assert "DAILY_LOSS_EVIDENCE_UNAVAILABLE" in result.rejection_codes
    assert "DAILY_ORDER_COUNT_EVIDENCE_UNAVAILABLE" in result.rejection_codes


def test_mandate_applies_daily_loss_and_order_limits_to_sell_orders():
    order = request(side=Side.SELL)
    result = authorize_mandated_order(
        mandate(max_daily_loss=Decimal("10"), max_orders_per_day=1),
        order,
        pretrade(order),
        snapshot(
            daily_loss=Decimal("10"),
            orders_today=1,
            current_position_notional=Decimal("200"),
            available_position_notional=Decimal("200"),
        ),
        workspace_id=WORKSPACE,
        now=NOW,
    )

    assert not result.allowed
    assert "DAILY_LOSS_LIMIT_REACHED" in result.rejection_codes
    assert "DAILY_ORDER_LIMIT_REACHED" in result.rejection_codes


def test_mandate_rejects_expired_or_revoked_mandate_and_wrong_workspace():
    order = request()
    expired = authorize_mandated_order(
        mandate(expires_at=NOW),
        order, pretrade(order), snapshot(),
        workspace_id=WORKSPACE, now=NOW,
    )
    revoked = authorize_mandated_order(
        mandate(revoked_at=NOW - timedelta(seconds=1)),
        order, pretrade(order), snapshot(),
        workspace_id=WORKSPACE, now=NOW,
    )
    other_workspace = authorize_mandated_order(
        mandate(), order, pretrade(order), snapshot(),
        workspace_id="other-workspace", now=NOW,
    )
    assert "MANDATE_OUTSIDE_VALIDITY" in expired.rejection_codes
    assert "MANDATE_REVOKED" in revoked.rejection_codes
    assert "WORKSPACE_MISMATCH" in other_workspace.rejection_codes


def test_mandate_rejects_sell_above_existing_position():
    order = request(side=Side.SELL, quantity=Decimal("3"))
    result = authorize_mandated_order(
        mandate(), order, pretrade(order),
        snapshot(current_position_notional=Decimal("100")),
        workspace_id=WORKSPACE, now=NOW,
    )
    assert "SELL_EXCEEDS_CONFIRMED_POSITION" in result.rejection_codes


def test_mandate_rejects_sell_that_exceeds_unlocked_base_balance():
    order = request(side=Side.SELL, quantity=Decimal("1.5"))
    result = authorize_mandated_order(
        mandate(),
        order,
        pretrade(order),
        snapshot(
            current_position_notional=Decimal("200"),
            available_position_notional=Decimal("100"),
        ),
        workspace_id=WORKSPACE,
        now=NOW,
    )
    assert "SELL_EXCEEDS_CONFIRMED_POSITION" in result.rejection_codes


def test_mandate_allows_sell_within_unlocked_base_balance():
    order = request(side=Side.SELL, quantity=Decimal("1.5"))
    result = authorize_mandated_order(
        mandate(),
        order,
        pretrade(order),
        snapshot(
            current_position_notional=Decimal("200"),
            available_position_notional=Decimal("150"),
        ),
        workspace_id=WORKSPACE,
        now=NOW,
    )
    assert result.allowed
    assert result.rejection_codes == ()


def test_only_humans_can_approve_a_mandate():
    with pytest.raises(ValueError, match="human"):
        mandate(approved_actor_type="agent")


def test_mandate_rejects_account_snapshot_in_another_currency():
    order = request()
    result = authorize_mandated_order(
        mandate(),
        order,
        pretrade(order),
        snapshot(quote_currency="USD"),
        workspace_id=WORKSPACE,
        now=NOW,
    )
    assert "ACCOUNT_SNAPSHOT_CURRENCY_MISMATCH" in result.rejection_codes

def test_mandate_rejects_order_semantics_not_in_approved_scope():
    order = request()
    disallowed_order = ExecutionRequest(order.intent, time_in_force="IOC")
    result = authorize_mandated_order(
        mandate(),
        disallowed_order,
        pretrade(disallowed_order),
        snapshot(),
        workspace_id=WORKSPACE,
        now=NOW,
    )
    assert "TIME_IN_FORCE_NOT_ALLOWED" in result.rejection_codes

def test_limit_order_price_is_inside_mandate_deviation_and_notional_caps():
    order = request(quantity=Decimal("2"))
    limit_order = ExecutionRequest(
        order.intent,
        order_type=OrderType.LIMIT,
        limit_price=Decimal("200"),
    )
    result = authorize_mandated_order(
        mandate(
            allowed_order_types=(OrderType.LIMIT,),
            max_order_notional=Decimal("500"),
            max_slippage_bps=Decimal("100"),
        ),
        limit_order,
        pretrade(limit_order),
        snapshot(),
        workspace_id=WORKSPACE,
        now=NOW,
    )
    assert result.order_notional == Decimal("400")
    assert "LIMIT_PRICE_DEVIATION_EXCEEDED" in result.rejection_codes


def test_limit_order_uses_limit_price_for_maximum_order_notional():
    order = request(quantity=Decimal("2"))
    limit_order = ExecutionRequest(
        order.intent,
        order_type=OrderType.LIMIT,
        limit_price=Decimal("300"),
    )
    result = authorize_mandated_order(
        mandate(
            allowed_order_types=(OrderType.LIMIT,),
            max_order_notional=Decimal("500"),
            max_slippage_bps=Decimal("25000"),
        ),
        limit_order,
        pretrade(limit_order),
        snapshot(),
        workspace_id=WORKSPACE,
        now=NOW,
    )
    assert result.order_notional == Decimal("600")
    assert "MAX_ORDER_NOTIONAL_EXCEEDED" in result.rejection_codes
