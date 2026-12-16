"""Deterministic multi-instrument paper portfolio simulation.

The engine replays each instrument on its own chronological bar series while
sharing one cash account, one risk budget, one policy gate and one SQLite
ledger. It never connects to broker or exchange-private APIs.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_DOWN

from atlas_quant.compliance.policy import (
    ShariahPolicy,
    ShariahReview,
    Side,
    TradeProposal,
    TransactionKind,
)
from atlas_quant.data.validation import validate_bars
from atlas_quant.models import AssetClass, MarketBar
from atlas_quant.paper.contracts import (
    OrderIntent,
    PaperFill,
    PaperOrder,
    PaperOrderStatus,
    PortfolioSnapshot,
)
from atlas_quant.paper.ledger import InsufficientCashError, LedgerError, PaperLedger
from atlas_quant.paper.pretrade import PreTradeDecision, evaluate_pretrade
from atlas_quant.paper.risk import MarketDataStatus, RiskConfig, RiskContext, RiskEngine
from atlas_quant.research.strategies import LongOnlyStrategy


def _positive_decimal(value: Decimal, field: str, *, allow_zero: bool = False) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field} must use Decimal")
    if not value.is_finite() or value < 0 or (not allow_zero and value == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field} must be a finite {qualifier} Decimal")


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must not be empty")
    normalized = re.sub(r"[^A-Za-z0-9._:-]+", "-", value.strip()).strip("-")
    if not normalized:
        raise ValueError(f"{field} must contain identifier characters")
    return normalized


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _quantize_quantity(value: Decimal, precision: int) -> Decimal:
    quantum = Decimal("1").scaleb(-precision)
    return value.quantize(quantum, rounding=ROUND_DOWN)


def _validate_series(instrument_id: str, bars: Sequence[MarketBar]) -> tuple[MarketBar, ...]:
    if len(bars) < 3:
        raise ValueError(f"{instrument_id} requires at least three market bars")
    if any(not isinstance(bar, MarketBar) for bar in bars):
        raise TypeError(f"{instrument_id} bars must contain MarketBar records")
    report = validate_bars(list(bars))
    if not report.is_valid:
        codes = ", ".join(sorted({issue.code for issue in report.issues}))
        raise ValueError(f"{instrument_id} market data failed validation: {codes}")
    ordered = tuple(bars)
    for index, bar in enumerate(ordered):
        if bar.instrument_id != instrument_id:
            raise ValueError("bars_by_instrument key must match every MarketBar.instrument_id")
        if bar.asset_class is AssetClass.FX:
            raise ValueError("FX instruments are not supported by the multi-market paper runner")
        if min(bar.open, bar.high, bar.low, bar.close) <= 0:
            raise ValueError("all OHLC prices must be positive")
        if not bar.volume.is_finite() or bar.volume < 0:
            raise ValueError("volume must be finite and non-negative")
        if index and _utc(bar.timestamp, "bar.timestamp") <= _utc(
            ordered[index - 1].timestamp, "previous bar timestamp"
        ):
            raise ValueError(f"{instrument_id} bars must be strictly chronological")
        if (
            bar.asset_class is not ordered[0].asset_class
            or bar.currency != ordered[0].currency
            or bar.venue != ordered[0].venue
            or bar.timeframe != ordered[0].timeframe
        ):
            raise ValueError(f"{instrument_id} market identity cannot change within one series")
    return ordered


@dataclass(frozen=True, slots=True)
class MultiMarketPaperSimulationConfig:
    """Shared paper-account settings for multiple independently sampled markets."""

    initial_cash_by_currency: Mapping[str, Decimal]
    base_currency: str
    fee_bps: Decimal = Decimal("5")
    slippage_bps: Decimal = Decimal("5")
    minimum_trade_notional_base: Decimal = Decimal("1")
    quantity_precision: int = 8
    risk_config: RiskConfig | None = None
    shariah_policy: ShariahPolicy | None = None
    manual_halt: bool = False
    manual_halt_reason: str | None = None
    strategy_version: str = "1.0.0"

    def __post_init__(self) -> None:
        if not isinstance(self.initial_cash_by_currency, Mapping) or not self.initial_cash_by_currency:
            raise ValueError("initial_cash_by_currency must contain at least one balance")
        if not isinstance(self.base_currency, str) or not re.fullmatch(r"[A-Z0-9]{2,12}", self.base_currency):
            raise ValueError("base_currency must be an uppercase currency or asset code")
        normalized: dict[str, Decimal] = {}
        for currency, amount in self.initial_cash_by_currency.items():
            if not isinstance(currency, str) or not re.fullmatch(r"[A-Z0-9]{2,12}", currency):
                raise ValueError("opening balance keys must be three-letter uppercase codes")
            _positive_decimal(amount, f"initial_cash_by_currency[{currency}]", allow_zero=True)
            normalized[currency] = amount
        if self.base_currency not in normalized:
            raise ValueError("initial_cash_by_currency must include base_currency")
        if not any(amount > 0 for amount in normalized.values()):
            raise ValueError("at least one opening balance must be positive")
        object.__setattr__(self, "initial_cash_by_currency", dict(sorted(normalized.items())))
        _positive_decimal(self.fee_bps, "fee_bps", allow_zero=True)
        _positive_decimal(self.slippage_bps, "slippage_bps", allow_zero=True)
        _positive_decimal(self.minimum_trade_notional_base, "minimum_trade_notional_base")
        if self.fee_bps + self.slippage_bps >= Decimal("10000"):
            raise ValueError("combined fee and slippage must be below 10,000 basis points")
        if (
            not isinstance(self.quantity_precision, int)
            or isinstance(self.quantity_precision, bool)
            or not 0 <= self.quantity_precision <= 18
        ):
            raise ValueError("quantity_precision must be an integer from 0 to 18")
        if self.risk_config is not None and not isinstance(self.risk_config, RiskConfig):
            raise TypeError("risk_config must be a RiskConfig or None")
        if self.shariah_policy is not None and not isinstance(self.shariah_policy, ShariahPolicy):
            raise TypeError("shariah_policy must be a ShariahPolicy or None")
        if not isinstance(self.manual_halt, bool):
            raise TypeError("manual_halt must be a boolean")
        if self.manual_halt and (
            not isinstance(self.manual_halt_reason, str) or not self.manual_halt_reason.strip()
        ):
            raise ValueError("manual_halt_reason is required when manual_halt is active")
        if not isinstance(self.strategy_version, str) or not self.strategy_version.strip():
            raise ValueError("strategy_version must not be empty")

    @property
    def effective_risk_config(self) -> RiskConfig:
        risk = self.risk_config or RiskConfig()
        if risk.estimated_fee_bps < self.fee_bps + self.slippage_bps:
            raise ValueError(
                "risk estimated_fee_bps must cover the simulator fee plus slippage estimate"
            )
        return risk


@dataclass(frozen=True, slots=True)
class InstrumentTargetObservation:
    instrument_id: str
    strategy_name: str
    timestamp: datetime
    requested_weight: Decimal
    risk_limited_weight: Decimal

    def __post_init__(self) -> None:
        _identifier(self.instrument_id, "instrument_id")
        _identifier(self.strategy_name, "strategy_name")
        object.__setattr__(self, "timestamp", _utc(self.timestamp, "timestamp"))
        for field in ("requested_weight", "risk_limited_weight"):
            value = getattr(self, field)
            if not isinstance(value, Decimal) or not value.is_finite() or not Decimal("0") <= value <= Decimal("1"):
                raise ValueError(f"{field} must be a finite Decimal between zero and one")


@dataclass(frozen=True, slots=True)
class MultiMarketPaperSimulationResult:
    account_id: str
    base_currency: str
    initial_cash_by_currency: tuple[tuple[str, Decimal], ...]
    snapshots: tuple[PortfolioSnapshot, ...]
    orders: tuple[PaperOrder, ...]
    fills: tuple[PaperFill, ...]
    pretrade_decisions: tuple[PreTradeDecision, ...]
    target_weights: tuple[InstrumentTargetObservation, ...]
    total_return: Decimal
    max_drawdown: Decimal
    audit_chain_verified: bool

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
    def cancelled_order_count(self) -> int:
        return sum(order.status is PaperOrderStatus.CANCELLED for order in self.orders)

    @property
    def filled_order_count(self) -> int:
        return sum(order.status is PaperOrderStatus.FILLED for order in self.orders)


def _maximum_drawdown(
    snapshots: Sequence[PortfolioSnapshot], initial_equity: Decimal
) -> Decimal:
    peak = initial_equity
    maximum = Decimal("0")
    for snapshot in snapshots:
        peak = max(peak, snapshot.equity)
        if peak > 0:
            maximum = max(maximum, (peak - snapshot.equity) / peak)
    return maximum


def run_multi_market_paper(
    bars_by_instrument: Mapping[str, Sequence[MarketBar]],
    strategies: Mapping[str, LongOnlyStrategy],
    ledger: PaperLedger,
    *,
    account_id: str,
    config: MultiMarketPaperSimulationConfig,
    fx_rates: Mapping[str, Decimal] | None = None,
    reviews: Mapping[str, ShariahReview] | None = None,
) -> MultiMarketPaperSimulationResult:
    """Replay multiple instruments through one account, policy gate and risk budget.

    Each strategy sees only its instrument's historical prefix. An accepted
    order is filled at that instrument's next available bar close. Events at a
    shared timestamp are handled in sorted instrument-id order; cash reserved
    by an earlier accepted buy is unavailable to later proposals at that
    timestamp. Non-base valuation rates are explicit caller inputs and are
    never used as executable FX quotes.
    """
    if not isinstance(bars_by_instrument, Mapping) or not bars_by_instrument:
        raise ValueError("bars_by_instrument must contain at least one instrument series")
    if set(bars_by_instrument) != set(strategies):
        raise ValueError("strategies must contain exactly one strategy for every input instrument")
    if not isinstance(ledger, PaperLedger):
        raise TypeError("ledger must be a PaperLedger")
    if not isinstance(config, MultiMarketPaperSimulationConfig):
        raise TypeError("config must be a MultiMarketPaperSimulationConfig")

    account = _identifier(account_id, "account_id")
    series_map = {
        instrument_id: _validate_series(instrument_id, bars_by_instrument[instrument_id])
        for instrument_id in sorted(bars_by_instrument)
    }
    strategy_names: dict[str, str] = {}
    for instrument_id, strategy in strategies.items():
        name = _identifier(getattr(strategy, "name", ""), "strategy.name")
        if not callable(getattr(strategy, "target_weight", None)):
            raise TypeError(f"strategy for {instrument_id} must implement target_weight(history)")
        strategy_names[instrument_id] = name

    rate_map: dict[str, Decimal] = {}
    for currency, rate in (fx_rates or {}).items():
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z0-9]{2,12}", currency):
            raise ValueError("valuation currency keys must be uppercase currency or asset codes")
        _positive_decimal(rate, f"fx_rates[{currency}]")
        if currency == config.base_currency:
            raise ValueError("base_currency rate is implicit and must not be supplied")
        rate_map[currency] = rate

    required_currencies = {
        bar.currency for series in series_map.values() for bar in series
    } | set(config.initial_cash_by_currency)
    for currency in sorted(required_currencies - {config.base_currency}):
        if currency not in rate_map:
            raise ValueError(f"an explicit {currency}-to-{config.base_currency} valuation rate is required")

    opening_cash = dict(config.initial_cash_by_currency)
    for instrument_id, series in series_map.items():
        quote_currency = series[0].currency
        if quote_currency not in opening_cash:
            raise ValueError(
                f"opening cash must include {quote_currency} to fund {instrument_id} paper buys"
            )

    review_map = dict(reviews or {})
    for instrument_id, review in review_map.items():
        if not isinstance(review, ShariahReview):
            raise TypeError("review mapping values must be ShariahReview records")
        if instrument_id != review.instrument_id:
            raise ValueError("each review key must match its review instrument_id")

    risk_config = config.effective_risk_config
    risk_engine = RiskEngine(risk_config)
    policy = config.shariah_policy or ShariahPolicy()
    first_timestamp = min(_utc(series[0].timestamp, "first bar") for series in series_map.values())
    if not ledger.create_account(
        account,
        base_currency=config.base_currency,
        opening_cash=opening_cash,
        created_at=first_timestamp,
    ):
        raise LedgerError(
            "paper account already exists; use a fresh account id for a reproducible simulation"
        )

    def rate_for(currency: str) -> Decimal:
        return Decimal("1") if currency == config.base_currency else rate_map[currency]

    initial_equity = sum(
        (amount * rate_for(currency) for currency, amount in opening_cash.items()),
        Decimal("0"),
    )
    allocation_cap = min(
        risk_config.max_instrument_allocation_ratio,
        risk_config.max_asset_class_allocation_ratio,
        risk_config.max_gross_exposure_ratio,
    )

    timeline: dict[datetime, list[tuple[str, int, MarketBar]]] = {}
    for instrument_id, series in series_map.items():
        for index, bar in enumerate(series):
            timeline.setdefault(_utc(bar.timestamp, "bar.timestamp"), []).append(
                (instrument_id, index, bar)
            )
    for items in timeline.values():
        items.sort(key=lambda item: item[0])

    histories: dict[str, list[MarketBar]] = {key: [] for key in series_map}
    pending_orders: dict[str, PaperOrder] = {}
    orders: dict[str, PaperOrder] = {}
    fills: list[PaperFill] = []
    decisions: list[PreTradeDecision] = []
    targets: list[InstrumentTargetObservation] = []
    snapshots: list[PortfolioSnapshot] = []
    recent_order_times: list[datetime] = []
    pending_asset_exposure_base: dict[AssetClass, Decimal] = {}
    session_key = first_timestamp.date()
    session_start_equity = initial_equity
    peak_equity = initial_equity

    for timestamp in sorted(timeline):
        current_items = timeline[timestamp]
        current_session = timestamp.date()
        if current_session != session_key:
            if snapshots:
                session_start_equity = snapshots[-1].equity
            session_key = current_session

        # Fill first, then mark. Each instrument uses its own next bar.
        cancelled_at_timestamp: set[str] = set()
        for instrument_id, index, bar in current_items:
            pending = pending_orders.get(instrument_id)
            if pending is not None:
                intent = pending.intent
                slippage = config.slippage_bps / Decimal("10000")
                execution_price = (
                    bar.close * (Decimal("1") + slippage)
                    if intent.proposal.side is Side.BUY
                    else bar.close * (Decimal("1") - slippage)
                )
                fee_amount = intent.quantity * execution_price * config.fee_bps / Decimal("10000")
                fill = PaperFill(
                    fill_id=f"{pending.order_id}-fill",
                    order_id=pending.order_id,
                    intent_id=intent.intent_id,
                    instrument_id=instrument_id,
                    side=intent.proposal.side,
                    quantity=intent.quantity,
                    price=execution_price,
                    quote_currency=intent.quote_currency,
                    fee_amount=fee_amount,
                    fee_currency=intent.quote_currency,
                    slippage_bps=config.slippage_bps,
                    filled_at=timestamp,
                )
                try:
                    ledger.apply_fill(account, fill)
                except InsufficientCashError:
                    # A next-bar price gap can make a previously affordable
                    # intent exceed its reservation. Cancel and release it;
                    # never silently borrow unreserved cash.
                    cancelled = PaperOrder(
                        order_id=pending.order_id,
                        intent=intent,
                        status=PaperOrderStatus.CANCELLED,
                        submitted_at=pending.submitted_at,
                        updated_at=timestamp,
                    )
                    ledger.record_order(account, cancelled)
                    orders[pending.order_id] = cancelled
                    pending_orders.pop(instrument_id)
                    cancelled_at_timestamp.add(instrument_id)
                    continue
                latest = ledger.get_order(account, pending.order_id)
                if latest is None:
                    raise LedgerError("filled paper order disappeared from the ledger")
                orders[pending.order_id] = latest
                fills.append(fill)
                pending_orders.pop(instrument_id)

            position = next(
                (item for item in ledger.get_positions(account) if item.instrument_id == instrument_id),
                None,
            )
            if position is not None:
                if position.marked_at < timestamp:
                    ledger.mark_to_market(
                        account, instrument_id, price=bar.close, marked_at=timestamp
                    )
                elif position.marked_at > timestamp:
                    raise LedgerError("position mark timestamp is ahead of the portfolio timeline")
            histories[instrument_id].append(bar)

        snapshot = ledger.get_portfolio_snapshot(
            account,
            snapshot_id=f"{account}-portfolio-{len(snapshots):06d}",
            captured_at=timestamp,
            fx_rates=rate_map,
        )
        snapshots.append(snapshot)
        peak_equity = max(peak_equity, snapshot.equity)
        working_snapshot = snapshot

        for instrument_id, index, bar in current_items:
            if index >= len(series_map[instrument_id]) - 1:
                continue
            if instrument_id in cancelled_at_timestamp:
                continue
            if instrument_id in pending_orders:
                continue

            raw_weight = strategies[instrument_id].target_weight(tuple(histories[instrument_id]))
            try:
                requested_weight = Decimal(str(raw_weight))
            except (TypeError, ValueError, ArithmeticError) as exc:
                raise ValueError(f"{instrument_id} strategy target weight must be numeric") from exc
            if (
                not requested_weight.is_finite()
                or not Decimal("0") <= requested_weight <= Decimal("1")
            ):
                raise ValueError(f"{instrument_id} strategy target weight must be between zero and one")
            risk_weight = min(requested_weight, allocation_cap)
            targets.append(
                InstrumentTargetObservation(
                    instrument_id=instrument_id,
                    strategy_name=strategy_names[instrument_id],
                    timestamp=timestamp,
                    requested_weight=requested_weight,
                    risk_limited_weight=risk_weight,
                )
            )

            rate = rate_for(bar.currency)
            current_position = next(
                (
                    item for item in working_snapshot.positions
                    if item.instrument_id == instrument_id
                ),
                None,
            )
            current_value_base = (
                current_position.market_value * rate
                if current_position is not None
                else Decimal("0")
            )
            target_value_base = working_snapshot.equity * risk_weight
            delta_base = target_value_base - current_value_base
            if abs(delta_base) < config.minimum_trade_notional_base:
                continue

            side = Side.BUY if delta_base > 0 else Side.SELL
            order_notional_base = min(abs(delta_base), risk_config.max_order_notional_base)
            order_notional_quote = order_notional_base / rate
            quantity = _quantize_quantity(
                order_notional_quote / bar.close, config.quantity_precision
            )
            if side is Side.SELL and current_position is not None:
                quantity = min(quantity, current_position.quantity)
            if quantity <= 0:
                continue
            reference_notional_base = quantity * bar.close * rate
            if reference_notional_base < config.minimum_trade_notional_base:
                continue

            proposal = TradeProposal(
                instrument_id=instrument_id,
                asset_class=bar.asset_class,
                side=side,
                transaction_kind=TransactionKind.SPOT,
                cash_funded=True,
                ownership_confirmed=side is Side.SELL,
                possession_confirmed=side is Side.SELL,
            )
            intent_id = f"{account}-{timestamp.strftime('%Y%m%dT%H%M%S')}-{_identifier(instrument_id, 'instrument')}-intent"
            order_id = f"{intent_id}-order"
            intent = OrderIntent(
                intent_id=intent_id,
                proposal=proposal,
                quantity=quantity,
                quote_currency=bar.currency,
                strategy_id=strategy_names[instrument_id],
                strategy_version=config.strategy_version,
                proposed_at=timestamp,
                reference_price=bar.close,
                signal_id=f"{strategy_names[instrument_id]}-{timestamp.strftime('%Y%m%dT%H%M%S')}",
            )
            pending = PaperOrder(
                order_id=order_id,
                intent=intent,
                status=PaperOrderStatus.PENDING_REVIEW,
                submitted_at=timestamp,
                updated_at=timestamp,
            )
            ledger.record_order(account, pending)

            risk_context = RiskContext(
                portfolio=working_snapshot,
                now=timestamp,
                market_data_status=(
                    MarketDataStatus.STALE
                    if any(
                        timestamp - position.marked_at
                        > timedelta(
                            seconds=risk_config.max_market_data_age_seconds
                        )
                        for position in working_snapshot.positions
                    )
                    else MarketDataStatus.VALID
                ),
                market_data_timestamp=timestamp,
                session_start_equity=session_start_equity,
                peak_equity=peak_equity,
                fx_rates=tuple(sorted(rate_map.items())),
                recent_order_times=tuple(recent_order_times),
                manual_halt=config.manual_halt,
                manual_halt_reason=config.manual_halt_reason,
                pending_asset_class_exposure_base=tuple(
                    sorted(
                        pending_asset_exposure_base.items(),
                        key=lambda item: item[0].value,
                    )
                ),
            )
            gate = evaluate_pretrade(
                intent,
                review_map.get(instrument_id),
                risk_engine,
                risk_context,
                decision_id=f"{intent_id}-gate",
                shariah_policy=policy,
            )
            ledger.record_pretrade_decision(account, order_id, gate)
            decisions.append(gate)
            recent_order_times.append(timestamp)

            if gate.allowed:
                if side is Side.BUY:
                    modeled_fill_cost = (
                        Decimal("1") + config.slippage_bps / Decimal("10000")
                    ) * (
                        Decimal("1") + config.fee_bps / Decimal("10000")
                    )
                    configured_cost_allowance = (
                        Decimal("1") + risk_config.estimated_fee_bps / Decimal("10000")
                    )
                    reserve_amount = (
                        quantity * bar.close * max(modeled_fill_cost, configured_cost_allowance)
                    )
                    ledger.reserve_cash(
                        account,
                        order_id,
                        currency=bar.currency,
                        amount=reserve_amount,
                        reserved_at=timestamp,
                    )
                accepted = PaperOrder(
                    order_id=order_id,
                    intent=intent,
                    status=PaperOrderStatus.ACCEPTED,
                    submitted_at=timestamp,
                    updated_at=timestamp,
                )
                ledger.record_order(account, accepted)
                orders[order_id] = accepted
                pending_orders[instrument_id] = accepted

                # Reflect accepted intents in the shared risk view before a
                # second instrument at this timestamp is evaluated.
                if side is Side.BUY:
                    pending_class_delta = reference_notional_base
                    projected_gross_delta = reference_notional_base
                else:
                    reduction_base = (
                        current_position.market_value
                        * (quantity / current_position.quantity)
                        * rate
                    ) if current_position is not None else Decimal("0")
                    pending_class_delta = -reduction_base
                    projected_gross_delta = -reduction_base
                pending_asset_exposure_base[bar.asset_class] = max(
                    Decimal("0"),
                    pending_asset_exposure_base.get(bar.asset_class, Decimal("0"))
                    + pending_class_delta,
                )
                working_snapshot = replace(
                    working_snapshot,
                    cash_balances=ledger.get_cash_balances(account),
                    gross_exposure=max(
                        Decimal("0"), working_snapshot.gross_exposure + projected_gross_delta
                    ),
                )
            else:
                rejected = PaperOrder(
                    order_id=order_id,
                    intent=intent,
                    status=PaperOrderStatus.REJECTED,
                    submitted_at=timestamp,
                    updated_at=timestamp,
                    rejection_code=gate.rejection_code or "pretrade_gate_rejected",
                )
                ledger.record_order(account, rejected)
                orders[order_id] = rejected

    if pending_orders:
        unfilled = ", ".join(sorted(pending_orders))
        raise LedgerError(f"multi-market simulation ended with accepted unfilled orders: {unfilled}")

    if not snapshots:
        raise LedgerError("multi-market simulation produced no portfolio snapshots")
    final_snapshot = snapshots[-1]
    total_return = final_snapshot.equity / initial_equity - Decimal("1")
    max_drawdown = _maximum_drawdown(snapshots, initial_equity)
    audit_verified = ledger.verify_audit_chain(account)
    if not audit_verified:
        raise LedgerError("paper ledger audit hash chain verification failed")

    return MultiMarketPaperSimulationResult(
        account_id=account,
        base_currency=config.base_currency,
        initial_cash_by_currency=tuple(sorted(opening_cash.items())),
        snapshots=tuple(snapshots),
        orders=tuple(orders[key] for key in sorted(orders)),
        fills=tuple(fills),
        pretrade_decisions=tuple(decisions),
        target_weights=tuple(targets),
        total_return=total_return,
        max_drawdown=max_drawdown,
        audit_chain_verified=audit_verified,
    )
