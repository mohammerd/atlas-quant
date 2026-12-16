"""One-instrument, next-bar paper strategy simulation.

Strategies receive only the historical prefix through the current close and
return a long/cash target weight. Orders are proposed after that close, passed
through the independent pre-trade gates, and filled at the following bar.
This module has no live broker or exchange-private API.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal, ROUND_DOWN
from collections.abc import Mapping, Sequence

from atlas_quant.compliance.policy import ShariahPolicy, ShariahReview, Side, TradeProposal, TransactionKind
from atlas_quant.data.corporate_actions import (
    CashDividend,
    CorporateActionEvent,
    EquityCorporateActionSnapshot,
    StockSplit,
    UnsupportedCorporateAction,
    validate_corporate_action_snapshot,
)
from atlas_quant.data.validation import validate_bars
from atlas_quant.models import MarketBar, VolumeType
from atlas_quant.paper.contracts import (
    OrderIntent,
    PaperFill,
    PaperOrder,
    PaperOrderStatus,
    PortfolioSnapshot,
)
from atlas_quant.paper.ledger import LedgerError, PaperLedger
from atlas_quant.paper.pretrade import PreTradeDecision, evaluate_pretrade
from atlas_quant.paper.risk import MarketDataStatus, RiskConfig, RiskContext, RiskEngine
from atlas_quant.research.strategies import LongOnlyStrategy


def _decimal(value: Decimal, field_name: str, *, allow_zero: bool = False) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must use Decimal")
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if value < 0 or (not allow_zero and value == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field_name} must be {qualifier}")


def _safe_identifier(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty")
    normalized = re.sub(r"[^A-Za-z0-9._:-]+", "-", value.strip()).strip("-")
    if not normalized:
        raise ValueError(f"{field_name} must contain identifier characters")
    return normalized


@dataclass(frozen=True, slots=True)
class PaperSimulationConfig:
    """Deterministic paper-simulation settings; no broker configuration exists."""

    initial_cash: Decimal = Decimal("10000")
    fee_bps: Decimal = Decimal("5")
    slippage_bps: Decimal = Decimal("5")
    minimum_trade_notional: Decimal = Decimal("1")
    quantity_precision: int = 8
    risk_config: RiskConfig | None = None
    shariah_policy: ShariahPolicy | None = None
    manual_halt: bool = False
    manual_halt_reason: str | None = None
    strategy_version: str = "1.0.0"

    def __post_init__(self) -> None:
        _decimal(self.initial_cash, "initial_cash")
        _decimal(self.fee_bps, "fee_bps", allow_zero=True)
        _decimal(self.slippage_bps, "slippage_bps", allow_zero=True)
        _decimal(self.minimum_trade_notional, "minimum_trade_notional")
        if self.fee_bps + self.slippage_bps >= Decimal("10000"):
            raise ValueError("combined fee and slippage rates must be below 10,000 basis points")
        if (
            not isinstance(self.quantity_precision, int)
            or isinstance(self.quantity_precision, bool)
            or not 0 <= self.quantity_precision <= 18
        ):
            raise ValueError("quantity_precision must be an integer between 0 and 18")
        if self.risk_config is not None and not isinstance(self.risk_config, RiskConfig):
            raise TypeError("risk_config must be a RiskConfig or None")
        if self.shariah_policy is not None and not isinstance(self.shariah_policy, ShariahPolicy):
            raise TypeError("shariah_policy must be a ShariahPolicy or None")
        if not isinstance(self.manual_halt, bool):
            raise TypeError("manual_halt must be a boolean")
        if self.manual_halt and (
            self.manual_halt_reason is None or not self.manual_halt_reason.strip()
        ):
            raise ValueError("manual_halt_reason is required when manual_halt is active")
        if not self.strategy_version.strip():
            raise ValueError("strategy_version must not be empty")

    @property
    def effective_risk_config(self) -> RiskConfig:
        risk = self.risk_config or RiskConfig()
        estimated_cost = self.fee_bps + self.slippage_bps
        if risk.estimated_fee_bps < estimated_cost:
            raise ValueError(
                "risk estimated_fee_bps must cover the simulator's fee plus slippage estimate"
            )
        return risk


@dataclass(frozen=True, slots=True)
class TargetWeightObservation:
    timestamp: datetime
    requested_weight: Decimal
    risk_limited_weight: Decimal


@dataclass(frozen=True, slots=True)
class PaperSimulationResult:
    account_id: str
    strategy_name: str
    base_currency: str
    initial_cash: Decimal
    snapshots: tuple[PortfolioSnapshot, ...]
    orders: tuple[PaperOrder, ...]
    fills: tuple[PaperFill, ...]
    pretrade_decisions: tuple[PreTradeDecision, ...]
    target_weights: tuple[TargetWeightObservation, ...]
    total_return: Decimal
    max_drawdown: Decimal
    audit_chain_verified: bool
    corporate_action_snapshot_sha256: str | None = None
    corporate_actions_applied: tuple[str, ...] = ()

    @property
    def accepted_order_count(self) -> int:
        return sum(
            order.status in {
                PaperOrderStatus.ACCEPTED,
                PaperOrderStatus.PARTIALLY_FILLED,
                PaperOrderStatus.FILLED,
            }
            for order in self.orders
        )

    @property
    def rejected_order_count(self) -> int:
        return sum(order.status is PaperOrderStatus.REJECTED for order in self.orders)

    @property
    def filled_order_count(self) -> int:
        return sum(order.status is PaperOrderStatus.FILLED for order in self.orders)


def _validate_bars(bars: Sequence[MarketBar]) -> None:
    if len(bars) < 3:
        raise ValueError("at least three market bars are required for paper simulation")
    report = validate_bars(list(bars))
    if not report.is_valid:
        if any(issue.code == "out_of_order_bar" for issue in report.issues):
            raise ValueError("market bars must be strictly increasing by timestamp")
        codes = ", ".join(sorted({issue.code for issue in report.issues}))
        raise ValueError(f"market data failed validation: {codes}")

    first = bars[0]
    for index, bar in enumerate(bars):
        if (bar.instrument_id, bar.asset_class, bar.venue, bar.timeframe, bar.currency) != (
            first.instrument_id,
            first.asset_class,
            first.venue,
            first.timeframe,
            first.currency,
        ):
            raise ValueError(
                "paper simulation requires one instrument, asset class, venue, timeframe and currency"
            )
        if index and bar.timestamp <= bars[index - 1].timestamp:
            raise ValueError("market bars must be strictly increasing by timestamp")
        if min(bar.open, bar.high, bar.low, bar.close) <= 0:
            raise ValueError("all OHLC prices must be positive")
        if not bar.volume.is_finite() or bar.volume < 0:
            raise ValueError("volume must be finite and non-negative")


def _quantize_quantity(value: Decimal, precision: int) -> Decimal:
    quantum = Decimal("1").scaleb(-precision)
    return value.quantize(quantum, rounding=ROUND_DOWN)


def _maximum_drawdown(snapshots: Sequence[PortfolioSnapshot], initial_cash: Decimal) -> Decimal:
    peak = initial_cash
    maximum = Decimal("0")
    for snapshot in snapshots:
        peak = max(peak, snapshot.equity)
        if peak > 0:
            maximum = max(maximum, (peak - snapshot.equity) / peak)
    return maximum


def _corporate_action_date(event: CorporateActionEvent) -> date:
    if isinstance(event, UnsupportedCorporateAction):
        return event.effective_date
    return event.ex_date


def _validate_corporate_action_input(
    bars: Sequence[MarketBar],
    snapshot: EquityCorporateActionSnapshot | None,
) -> tuple[CorporateActionEvent, ...]:
    if snapshot is None:
        return ()
    if not isinstance(snapshot, EquityCorporateActionSnapshot):
        raise TypeError("corporate_actions must be an EquityCorporateActionSnapshot or None")
    if bars[0].asset_class.value != "equity":
        raise ValueError("corporate-action snapshots are only supported for equity bars")
    if snapshot.instrument_id != bars[0].instrument_id:
        raise ValueError("corporate-action snapshot instrument does not match market bars")
    report = validate_corporate_action_snapshot(snapshot)
    if not report.is_valid:
        codes = ", ".join(sorted({issue.code for issue in report.issues}))
        raise ValueError(f"corporate-action snapshot failed validation: {codes}")
    first_day = bars[0].timestamp.astimezone(UTC).date()
    last_day = bars[-1].timestamp.astimezone(UTC).date()
    if snapshot.coverage_start > first_day or snapshot.coverage_end < last_day:
        raise ValueError("corporate-action snapshot must cover the full paper replay date range")
    if any(bar.adjustment != "unadjusted" for bar in bars):
        raise ValueError(
            "corporate-action-aware replay requires raw unadjusted OHLCV bars"
        )
    if any(
        bar.volume_type is not VolumeType.TRADED or bar.volume_unit != "shares"
        for bar in bars
    ):
        raise ValueError(
            "corporate-action-aware replay requires traded share volume"
        )
    observed_dates = {
        bar.timestamp.astimezone(UTC).date() for bar in bars
    }
    missing_action_dates = sorted(
        {
            _corporate_action_date(event)
            for event in snapshot.events
            if first_day <= _corporate_action_date(event) <= last_day
            and _corporate_action_date(event) not in observed_dates
        }
    )
    if missing_action_dates:
        raise ValueError(
            "corporate-action ex-date is missing from market bars: "
            + ", ".join(item.isoformat() for item in missing_action_dates)
        )
    return tuple(sorted(
        snapshot.events,
        key=lambda event: (
            _corporate_action_date(event),
            0 if isinstance(event, StockSplit) else 1,
            event.source,
            event.event_id,
        ),
    ))


def _strategy_history_with_splits(
    bars: Sequence[MarketBar],
    through_index: int,
    applied_splits: Sequence[StockSplit],
) -> list[MarketBar]:
    """Restate the visible prefix into current share units after known splits."""
    current_day = bars[through_index].timestamp.astimezone(UTC).date()
    history: list[MarketBar] = []
    for bar in bars[: through_index + 1]:
        bar_day = bar.timestamp.astimezone(UTC).date()
        factor = Decimal("1")
        for split in applied_splits:
            if bar_day < split.ex_date <= current_day:
                factor *= split.new_shares_per_old_share
        if factor == 1:
            history.append(bar)
            continue
        history.append(replace(
            bar,
            open=bar.open / factor,
            high=bar.high / factor,
            low=bar.low / factor,
            close=bar.close / factor,
            volume=bar.volume * factor,
            adjustment="corporate_action_adjusted_for_strategy",
        ))
    return history


def run_paper_strategy(
    bars: Sequence[MarketBar],
    strategy: LongOnlyStrategy,
    ledger: PaperLedger,
    *,
    account_id: str,
    reviews: Mapping[str, ShariahReview] | None = None,
    config: PaperSimulationConfig | None = None,
    corporate_actions: EquityCorporateActionSnapshot | None = None,
) -> PaperSimulationResult:
    """Replay a strategy through Shariah/risk gates and the paper ledger.

    For each bar, the pending intent from the previous close is filled at the
    current close with configured slippage and fees. Only after that fill and
    valuation does the strategy receive the history ending at the current bar.
    No future bar is passed to the strategy.
    """
    _validate_bars(bars)
    action_events = _validate_corporate_action_input(bars, corporate_actions)
    config = config if config is not None else PaperSimulationConfig()
    if not isinstance(ledger, PaperLedger):
        raise TypeError("ledger must be a PaperLedger")
    account = _safe_identifier(account_id, "account_id")
    strategy_name = _safe_identifier(getattr(strategy, "name", ""), "strategy.name")
    if not callable(getattr(strategy, "target_weight", None)):
        raise TypeError("strategy must implement target_weight(history)")
    review_map = dict(reviews or {})
    for key, review in review_map.items():
        if not isinstance(review, ShariahReview):
            raise TypeError("review mapping values must be ShariahReview records")
        if key != review.instrument_id:
            raise ValueError("each review key must match its ShariahReview instrument_id")

    risk_config = config.effective_risk_config
    risk_engine = RiskEngine(risk_config)
    shariah_policy = config.shariah_policy or ShariahPolicy()
    first = bars[0]
    if not ledger.create_account(
        account,
        base_currency=first.currency,
        opening_cash={first.currency: config.initial_cash},
        created_at=first.timestamp,
    ):
        raise LedgerError(
            "paper account already exists; use a fresh account id for a reproducible simulation"
        )

    pending_order: PaperOrder | None = None
    recent_order_times: list[datetime] = []
    snapshots: list[PortfolioSnapshot] = []
    orders: dict[str, PaperOrder] = {}
    fills: list[PaperFill] = []
    decisions: list[PreTradeDecision] = []
    targets: list[TargetWeightObservation] = []
    peak_equity = config.initial_cash
    session_start_equity = config.initial_cash
    session_key = first.timestamp.astimezone(UTC).date()
    strategy_id = strategy_name
    actions_by_date: dict[date, list[CorporateActionEvent]] = {}
    for event in action_events:
        event_date = _corporate_action_date(event)
        if bars[0].timestamp.astimezone(UTC).date() <= event_date <= bars[-1].timestamp.astimezone(UTC).date():
            actions_by_date.setdefault(event_date, []).append(event)
    applied_splits: list[StockSplit] = []
    applied_action_ids: list[str] = []

    allocation_cap = min(
        risk_config.max_instrument_allocation_ratio,
        risk_config.max_gross_exposure_ratio,
    )

    for index, bar in enumerate(bars):
        # Apply validated ex-date events before same-day simulated fills/marks.
        current_day = bar.timestamp.astimezone(UTC).date()
        todays_actions = actions_by_date.get(current_day, [])
        if any(isinstance(event, StockSplit) for event in todays_actions) and pending_order is not None:
            cancelled = PaperOrder(
                order_id=pending_order.order_id,
                intent=pending_order.intent,
                status=PaperOrderStatus.CANCELLED,
                submitted_at=pending_order.submitted_at,
                updated_at=bar.timestamp,
                filled_quantity=pending_order.filled_quantity,
                average_fill_price=pending_order.average_fill_price,
            )
            ledger.record_order(account, cancelled)
            orders[pending_order.order_id] = cancelled
            pending_order = None

        for event in todays_actions:
            if isinstance(event, UnsupportedCorporateAction):
                raise LedgerError(
                    f"unsupported corporate action cannot enter paper replay: {event.action_type}"
                )
            ledger.apply_corporate_action(account, event, applied_at=bar.timestamp)
            applied_action_ids.append(f"{event.source}:{event.event_id}")
            if isinstance(event, StockSplit):
                applied_splits.append(event)

        if corporate_actions is not None:
            ledger.settle_due_dividends(account, as_of=bar.timestamp)

        # V1 defines a risk session as a UTC calendar date. At a date boundary,
        # the previous bar's closing equity becomes the next session's baseline.
        current_session_key = bar.timestamp.astimezone(UTC).date()
        if current_session_key != session_key:
            if not snapshots:
                raise LedgerError("cannot roll a risk session without a prior portfolio snapshot")
            session_start_equity = snapshots[-1].equity
            session_key = current_session_key

        # Execute only an order proposed at the previous bar close.
        if pending_order is not None:
            intent = pending_order.intent
            slippage_fraction = config.slippage_bps / Decimal("10000")
            execution_price = (
                bar.close * (Decimal("1") + slippage_fraction)
                if intent.proposal.side is Side.BUY
                else bar.close * (Decimal("1") - slippage_fraction)
            )
            fee_amount = (
                intent.quantity * execution_price * config.fee_bps / Decimal("10000")
            )
            fill = PaperFill(
                fill_id=f"{pending_order.order_id}-fill",
                order_id=pending_order.order_id,
                intent_id=intent.intent_id,
                instrument_id=intent.proposal.instrument_id,
                side=intent.proposal.side,
                quantity=intent.quantity,
                price=execution_price,
                quote_currency=intent.quote_currency,
                fee_amount=fee_amount,
                fee_currency=intent.quote_currency,
                slippage_bps=config.slippage_bps,
                filled_at=bar.timestamp,
            )
            ledger.apply_fill(account, fill)
            fills.append(fill)
            latest_order = ledger.get_order(account, pending_order.order_id)
            if latest_order is None:
                raise LedgerError("filled order disappeared from the paper ledger")
            orders[pending_order.order_id] = latest_order
            pending_order = None

        # Mark pre-existing positions at the current close. A fill created at
        # this same timestamp is already marked at its actual simulated fill.
        for position in ledger.get_positions(account):
            if position.marked_at < bar.timestamp:
                ledger.mark_to_market(
                    account,
                    position.instrument_id,
                    price=bar.close,
                    marked_at=bar.timestamp,
                )
            elif position.marked_at > bar.timestamp:
                raise LedgerError("position mark timestamp is ahead of the simulation bar")

        snapshot = ledger.get_portfolio_snapshot(
            account,
            snapshot_id=f"{account}-snapshot-{index:06d}",
            captured_at=bar.timestamp,
        )
        snapshots.append(snapshot)
        peak_equity = max(peak_equity, snapshot.equity)

        # A signal on the final bar has no subsequent bar at which to fill.
        if index == len(bars) - 1:
            continue

        history = _strategy_history_with_splits(bars, index, applied_splits)
        raw_weight = strategy.target_weight(history)
        try:
            requested_weight = Decimal(str(raw_weight))
        except Exception as exc:
            raise ValueError("strategy target weight must be numeric") from exc
        if not requested_weight.is_finite() or not Decimal("0") <= requested_weight <= Decimal("1"):
            raise ValueError("strategy target weight must be finite and between 0 and 1")
        risk_limited_weight = min(requested_weight, allocation_cap)
        targets.append(
            TargetWeightObservation(
                timestamp=bar.timestamp,
                requested_weight=requested_weight,
                risk_limited_weight=risk_limited_weight,
            )
        )

        positions = ledger.get_positions(account)
        current_position = next(
            (item for item in positions if item.instrument_id == bar.instrument_id),
            None,
        )
        current_value = current_position.market_value if current_position is not None else Decimal("0")
        target_value = snapshot.equity * risk_limited_weight
        delta_value = target_value - current_value
        if abs(delta_value) < config.minimum_trade_notional:
            continue

        side = Side.BUY if delta_value > 0 else Side.SELL
        order_notional = min(abs(delta_value), risk_config.max_order_notional_base)
        quantity = _quantize_quantity(order_notional / bar.close, config.quantity_precision)
        if quantity <= 0:
            continue

        intent_id = f"{account}-{index:06d}-intent"
        order_id = f"{account}-{index:06d}-order"
        proposal = TradeProposal(
            instrument_id=bar.instrument_id,
            asset_class=bar.asset_class,
            side=side,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
            ownership_confirmed=side is Side.SELL,
            possession_confirmed=side is Side.SELL,
        )
        intent = OrderIntent(
            intent_id=intent_id,
            proposal=proposal,
            quantity=quantity,
            quote_currency=bar.currency,
            strategy_id=strategy_id,
            strategy_version=config.strategy_version,
            proposed_at=bar.timestamp,
            reference_price=bar.close,
            signal_id=f"{strategy_id}-{index:06d}",
        )
        pending = PaperOrder(
            order_id=order_id,
            intent=intent,
            status=PaperOrderStatus.PENDING_REVIEW,
            submitted_at=bar.timestamp,
            updated_at=bar.timestamp,
        )
        ledger.record_order(account, pending)
        risk_context = RiskContext(
            portfolio=snapshot,
            now=bar.timestamp,
            market_data_status=MarketDataStatus.VALID,
            market_data_timestamp=bar.timestamp,
            session_start_equity=session_start_equity,
            peak_equity=peak_equity,
            recent_order_times=tuple(recent_order_times),
            manual_halt=config.manual_halt,
            manual_halt_reason=config.manual_halt_reason,
        )
        gate = evaluate_pretrade(
            intent,
            review_map.get(bar.instrument_id),
            risk_engine,
            risk_context,
            decision_id=f"{account}-{index:06d}-gate",
            shariah_policy=shariah_policy,
        )
        ledger.record_pretrade_decision(account, order_id, gate)
        decisions.append(gate)
        recent_order_times.append(bar.timestamp)

        if gate.allowed:
            accepted = PaperOrder(
                order_id=order_id,
                intent=intent,
                status=PaperOrderStatus.ACCEPTED,
                submitted_at=bar.timestamp,
                updated_at=bar.timestamp,
            )
            ledger.record_order(account, accepted)
            orders[order_id] = accepted
            pending_order = accepted
        else:
            rejected = PaperOrder(
                order_id=order_id,
                intent=intent,
                status=PaperOrderStatus.REJECTED,
                submitted_at=bar.timestamp,
                updated_at=bar.timestamp,
                rejection_code=gate.rejection_code or "pretrade_gate_rejected",
            )
            ledger.record_order(account, rejected)
            orders[order_id] = rejected

    if pending_order is not None:
        raise LedgerError("simulation ended with an unfilled accepted order")

    final_snapshot = snapshots[-1]
    total_return = final_snapshot.equity / config.initial_cash - Decimal("1")
    max_drawdown = _maximum_drawdown(snapshots, config.initial_cash)
    audit_verified = ledger.verify_audit_chain(account)
    if not audit_verified:
        raise LedgerError("paper ledger audit hash chain verification failed")

    return PaperSimulationResult(
        account_id=account,
        strategy_name=strategy_name,
        base_currency=first.currency,
        initial_cash=config.initial_cash,
        snapshots=tuple(snapshots),
        orders=tuple(orders[key] for key in sorted(orders)),
        fills=tuple(fills),
        pretrade_decisions=tuple(decisions),
        target_weights=tuple(targets),
        total_return=total_return,
        max_drawdown=max_drawdown,
        audit_chain_verified=audit_verified,
        corporate_action_snapshot_sha256=(
            corporate_actions.sha256 if corporate_actions is not None else None
        ),
        corporate_actions_applied=tuple(applied_action_ids),
    )
