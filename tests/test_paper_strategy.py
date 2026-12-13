from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.paper.contracts import CashBalance, PortfolioSnapshot, Position
from atlas_quant.paper.strategy import PaperStrategyRunner, ProposalAction


NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


class FixedWeightStrategy:
    name = "fixed_weight"

    def __init__(self, weight):
        self.weight = weight
        self.received = None

    def target_weight(self, history):
        self.received = tuple(history)
        return self.weight


def make_bar(*, timestamp=NOW, close="100", instrument="ABC", currency="USD"):
    price = Decimal(close)
    return MarketBar(
        instrument_id=instrument,
        asset_class=AssetClass.EQUITY,
        venue="TEST",
        timestamp=timestamp,
        timeframe="1d",
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal("1000"),
        volume_unit="shares",
        currency=currency,
        volume_type=VolumeType.TRADED,
        source="test_fixture",
        adjustment="split_adjusted_test_fixture",
    )


def make_snapshot(*, cash="1000", position=None, captured_at=NOW, equity="1000", snapshot_id="snap-001"):
    positions = () if position is None else (position,)
    return PortfolioSnapshot(
        snapshot_id=snapshot_id,
        captured_at=captured_at,
        base_currency="USD",
        cash_balances=(CashBalance("USD", Decimal(cash)),),
        positions=positions,
        equity=Decimal(equity),
        gross_exposure=Decimal("0") if position is None else position.market_value,
        realized_pnl=Decimal("0"),
        unrealized_pnl=Decimal("0") if position is None else position.unrealized_pnl,
    )


def make_position(*, quantity="2", price="100", marked_at=NOW):
    return Position(
        instrument_id="ABC",
        asset_class=AssetClass.EQUITY,
        quantity=Decimal(quantity),
        average_entry_price=Decimal("90"),
        mark_price=Decimal(price),
        quote_currency="USD",
        marked_at=marked_at,
    )


def make_template(**changes):
    values = {
        "instrument_id": "ABC",
        "asset_class": AssetClass.EQUITY,
        "side": Side.BUY,
        "transaction_kind": TransactionKind.SPOT,
        "cash_funded": True,
    }
    values.update(changes)
    return TradeProposal(**values)


def make_runner(strategy, **changes):
    values = {
        "strategy_id": "fixed-weight",
        "strategy_version": "1.0.0",
        "minimum_trade_notional": Decimal("1"),
    }
    values.update(changes)
    return PaperStrategyRunner(strategy, **values)


def test_runner_creates_buy_intent_from_cash_allocation_without_execution():
    strategy = FixedWeightStrategy(0.25)
    runner = make_runner(strategy)
    result = runner.propose(
        [make_bar()],
        make_snapshot(),
        proposal_template=make_template(),
    )

    assert result.action is ProposalAction.BUY
    assert result.target_weight == Decimal("0.25")
    assert result.current_weight == Decimal("0")
    assert result.intent is not None
    assert result.intent.proposal.side is Side.BUY
    assert result.intent.quantity == Decimal("2.50")
    assert result.intent.reference_price == Decimal("100")
    assert result.intent.proposed_at == NOW
    assert strategy.received == (make_bar(),)


def test_runner_creates_sell_intent_but_does_not_invent_possession_evidence():
    strategy = FixedWeightStrategy(0.10)
    runner = make_runner(strategy)
    position = make_position()
    result = runner.propose(
        [make_bar()],
        make_snapshot(cash="800", position=position),
        proposal_template=make_template(),
    )

    assert result.action is ProposalAction.SELL
    assert result.intent is not None
    assert result.intent.quantity == Decimal("1.00")
    assert result.intent.proposal.side is Side.SELL
    assert result.intent.proposal.ownership_confirmed is False
    assert result.intent.proposal.possession_confirmed is False


def test_runner_returns_hold_when_allocation_is_already_at_target():
    strategy = FixedWeightStrategy(0.20)
    runner = make_runner(strategy)
    result = runner.propose(
        [make_bar()],
        make_snapshot(cash="800", position=make_position()),
        proposal_template=make_template(),
    )

    assert result.action is ProposalAction.HOLD
    assert result.intent is None
    assert result.notional_delta == Decimal("0.00")


def test_runner_respects_minimum_trade_notional():
    strategy = FixedWeightStrategy(Decimal("0.2005"))
    runner = make_runner(strategy, minimum_trade_notional=Decimal("1"))
    result = runner.propose(
        [make_bar()],
        make_snapshot(cash="800", position=make_position()),
        proposal_template=make_template(),
    )
    assert result.action is ProposalAction.HOLD
    assert result.intent is None


@pytest.mark.parametrize("weight", [Decimal("-0.1"), Decimal("1.1"), float("nan"), float("inf"), True])
def test_runner_rejects_invalid_strategy_weights(weight):
    runner = make_runner(FixedWeightStrategy(weight))
    with pytest.raises((TypeError, ValueError), match="target weight"):
        runner.propose([make_bar()], make_snapshot(), proposal_template=make_template())


def test_runner_rejects_portfolio_snapshot_older_than_signal_bar():
    runner = make_runner(FixedWeightStrategy(0.2))
    with pytest.raises(ValueError, match="cannot predate"):
        runner.propose(
            [make_bar()],
            make_snapshot(captured_at=NOW - timedelta(seconds=1)),
            proposal_template=make_template(),
        )


def test_runner_rejects_position_mark_that_does_not_match_latest_bar():
    runner = make_runner(FixedWeightStrategy(0.1))
    with pytest.raises(ValueError, match="marked at the latest"):
        runner.propose(
            [make_bar()],
            make_snapshot(position=make_position(marked_at=NOW - timedelta(days=1))),
            proposal_template=make_template(),
        )


def test_runner_rejects_position_price_that_does_not_match_latest_bar():
    runner = make_runner(FixedWeightStrategy(0.1))
    with pytest.raises(ValueError, match="mark price"):
        runner.propose(
            [make_bar()],
            make_snapshot(position=make_position(price="99")),
            proposal_template=make_template(),
        )


def test_runner_requires_base_currency_to_match_quote_currency():
    runner = make_runner(FixedWeightStrategy(0.2))
    snapshot = PortfolioSnapshot(
        snapshot_id="snap-eur",
        captured_at=NOW,
        base_currency="EUR",
        cash_balances=(CashBalance("EUR", Decimal("1000")),),
        positions=(),
        equity=Decimal("1000"),
        gross_exposure=Decimal("0"),
        realized_pnl=Decimal("0"),
        unrealized_pnl=Decimal("0"),
    )
    with pytest.raises(ValueError, match="quote currency"):
        runner.propose([make_bar()], snapshot, proposal_template=make_template())


def test_runner_rejects_non_spot_transaction_templates():
    runner = make_runner(FixedWeightStrategy(0.2))
    with pytest.raises(ValueError, match="spot transactions"):
        runner.propose(
            [make_bar()],
            make_snapshot(),
            proposal_template=make_template(transaction_kind=TransactionKind.FUTURE),
        )


def test_runner_rejects_mismatched_instrument_or_asset_class():
    runner = make_runner(FixedWeightStrategy(0.2))
    with pytest.raises(ValueError, match="instrument"):
        runner.propose(
            [make_bar(instrument="XYZ")],
            make_snapshot(),
            proposal_template=make_template(),
        )
    wrong_class = make_template(asset_class=AssetClass.CRYPTO)
    with pytest.raises(ValueError, match="asset class"):
        runner.propose([make_bar()], make_snapshot(), proposal_template=wrong_class)


def test_runner_rejects_invalid_or_out_of_order_history():
    runner = make_runner(FixedWeightStrategy(0.2))
    bars = [make_bar(timestamp=NOW), make_bar(timestamp=NOW - timedelta(days=1))]
    with pytest.raises(ValueError, match="chronological"):
        runner.propose(bars, make_snapshot(), proposal_template=make_template())


@pytest.mark.parametrize("close", ["-1", "NaN", "Infinity"])
def test_runner_rejects_non_positive_or_non_finite_market_prices(close):
    runner = make_runner(FixedWeightStrategy(0.2))
    with pytest.raises(ValueError, match="finite Decimal|prices must be positive"):
        runner.propose(
            [make_bar(close=close)],
            make_snapshot(),
            proposal_template=make_template(),
        )


def test_runner_rejects_multi_instrument_history():
    runner = make_runner(FixedWeightStrategy(0.2))
    bars = [make_bar(instrument="ABC"), make_bar(timestamp=NOW + timedelta(days=1), instrument="XYZ")]
    snapshot = make_snapshot(captured_at=NOW + timedelta(days=1))
    with pytest.raises(ValueError, match="one instrument"):
        runner.propose(bars, snapshot, proposal_template=make_template())


def test_runner_passes_only_the_supplied_historical_prefix_to_strategy():
    strategy = FixedWeightStrategy(0.2)
    runner = make_runner(strategy)
    bars = [
        make_bar(timestamp=NOW - timedelta(days=2), close="98"),
        make_bar(timestamp=NOW - timedelta(days=1), close="99"),
        make_bar(timestamp=NOW, close="100"),
    ]
    runner.propose(bars, make_snapshot(), proposal_template=make_template())
    assert strategy.received == tuple(bars)
    assert max(bar.timestamp for bar in strategy.received) == NOW


def test_runner_proposal_ids_are_deterministic_for_same_inputs():
    runner = make_runner(FixedWeightStrategy(0.2))
    first = runner.propose([make_bar()], make_snapshot(), proposal_template=make_template())
    second = runner.propose([make_bar()], make_snapshot(), proposal_template=make_template())
    assert first.intent is not None and second.intent is not None
    assert first.intent.intent_id == second.intent.intent_id
    assert first.intent.signal_id == second.intent.signal_id


def test_runner_identity_changes_with_strategy_version():
    first_runner = make_runner(FixedWeightStrategy(0.2), strategy_version="1.0.0")
    second_runner = make_runner(FixedWeightStrategy(0.2), strategy_version="1.0.1")
    first = first_runner.propose([make_bar()], make_snapshot(), proposal_template=make_template())
    second = second_runner.propose([make_bar()], make_snapshot(), proposal_template=make_template())
    assert first.intent is not None and second.intent is not None
    assert first.intent.intent_id != second.intent.intent_id


def test_unchanged_signal_deduplicates_across_snapshot_ids():
    runner = make_runner(FixedWeightStrategy(0.2))
    first = runner.propose(
        [make_bar()],
        make_snapshot(snapshot_id="snap-001"),
        proposal_template=make_template(),
    )
    second = runner.propose(
        [make_bar()],
        make_snapshot(snapshot_id="snap-002"),
        proposal_template=make_template(),
    )
    assert first.intent is not None and second.intent is not None
    assert first.intent.intent_id == second.intent.intent_id


def test_runner_identity_changes_when_governance_inputs_change():
    runner = make_runner(FixedWeightStrategy(0.2))
    standard = runner.propose(
        [make_bar()], make_snapshot(), proposal_template=make_template()
    )
    not_cash_funded = runner.propose(
        [make_bar()],
        make_snapshot(),
        proposal_template=make_template(cash_funded=False),
    )
    assert standard.intent is not None and not_cash_funded.intent is not None
    assert standard.intent.intent_id != not_cash_funded.intent.intent_id
    assert not_cash_funded.intent.proposal.cash_funded is False
