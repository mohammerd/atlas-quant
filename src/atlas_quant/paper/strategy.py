"""Convert research strategy target weights into paper-only order proposals.

This module creates OrderIntent records only. It cannot approve an intent,
write to the paper ledger, or execute an exchange/broker order.
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from enum import StrEnum
from math import isfinite

from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.data.validation import validate_bars
from atlas_quant.models import MarketBar
from atlas_quant.paper.contracts import OrderIntent, PortfolioSnapshot
from atlas_quant.research.strategies import LongOnlyStrategy


class ProposalAction(StrEnum):
    HOLD = "hold"
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True, slots=True)
class PaperStrategyProposal:
    """Auditable strategy output; an optional intent still requires both gates."""

    strategy_id: str
    strategy_version: str
    instrument_id: str
    signal_at: datetime
    action: ProposalAction
    current_weight: Decimal
    target_weight: Decimal
    notional_delta: Decimal
    reason: str
    intent: OrderIntent | None

    def __post_init__(self) -> None:
        for field_name in ("strategy_id", "strategy_version", "instrument_id", "reason"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must not be empty")
        if not isinstance(self.action, ProposalAction):
            raise TypeError("action must be a ProposalAction")
        if not isinstance(self.signal_at, datetime):
            raise TypeError("signal_at must be a datetime")
        if self.signal_at.tzinfo is None or self.signal_at.utcoffset() is None:
            raise ValueError("signal_at must be timezone-aware")
        object.__setattr__(self, "signal_at", self.signal_at.astimezone(UTC))
        for field_name in ("current_weight", "target_weight", "notional_delta"):
            value = getattr(self, field_name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{field_name} must be a finite Decimal")
        if self.target_weight < 0 or self.target_weight > 1:
            raise ValueError("target_weight must be between zero and one")
        if self.current_weight < 0:
            raise ValueError("current_weight cannot be negative")
        if self.action is ProposalAction.HOLD and self.intent is not None:
            raise ValueError("a hold proposal cannot contain an order intent")
        if self.action is not ProposalAction.HOLD and self.intent is None:
            raise ValueError("a buy/sell proposal requires an order intent")
        if self.action is ProposalAction.BUY and self.notional_delta <= 0:
            raise ValueError("a buy proposal requires a positive notional_delta")
        if self.action is ProposalAction.SELL and self.notional_delta >= 0:
            raise ValueError("a sell proposal requires a negative notional_delta")
        if self.intent is not None:
            if not isinstance(self.intent, OrderIntent):
                raise TypeError("intent must be an OrderIntent")
            if self.intent.proposal.instrument_id != self.instrument_id:
                raise ValueError("intent instrument must match the strategy proposal")
            if self.intent.proposed_at != self.signal_at:
                raise ValueError("intent timestamp must match the strategy signal timestamp")
            expected_side = Side.BUY if self.action is ProposalAction.BUY else Side.SELL
            if self.intent.proposal.side is not expected_side:
                raise ValueError("intent side must match the strategy proposal action")


def _require_history(history: Sequence[MarketBar]) -> tuple[MarketBar, ...]:
    if not isinstance(history, Sequence) or isinstance(history, (str, bytes)):
        raise TypeError("history must be a sequence of MarketBar records")
    bars = tuple(history)
    if not bars:
        raise ValueError("at least one validated market bar is required")
    if any(not isinstance(bar, MarketBar) for bar in bars):
        raise TypeError("history must contain only MarketBar records")
    for bar in bars:
        for field_name in ("open", "high", "low", "close", "volume"):
            value = getattr(bar, field_name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"market bar {field_name} must be a finite Decimal")
        if min(bar.open, bar.high, bar.low, bar.close) <= 0:
            raise ValueError("market bar OHLC prices must be positive")
        if bar.volume < 0:
            raise ValueError("market bar volume cannot be negative")

    report = validate_bars(list(bars))
    if not report.is_valid:
        codes = ", ".join(sorted({issue.code for issue in report.issues}))
        raise ValueError(f"strategy history failed market-data validation: {codes}")

    first = bars[0]
    for index, bar in enumerate(bars):
        if (
            bar.instrument_id,
            bar.asset_class,
            bar.venue,
            bar.timeframe,
            bar.currency,
        ) != (
            first.instrument_id,
            first.asset_class,
            first.venue,
            first.timeframe,
            first.currency,
        ):
            raise ValueError(
                "strategy history must contain one instrument, asset class, "
                "venue, timeframe and quote currency"
            )
        if index and bar.timestamp <= bars[index - 1].timestamp:
            raise ValueError("strategy history must be strictly chronological")
    return bars


def _target_weight(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise TypeError("strategy target weight must be a finite numeric value")
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("strategy target weight must be finite")
    result = Decimal(str(value))
    if not result.is_finite() or not Decimal("0") <= result <= Decimal("1"):
        raise ValueError("strategy target weight must be between zero and one")
    return result


class PaperStrategyRunner:
    """Create a single instrument's cash/long rebalance proposal from bar history."""

    def __init__(
        self,
        strategy: LongOnlyStrategy,
        *,
        strategy_id: str,
        strategy_version: str,
        minimum_trade_notional: Decimal = Decimal("1"),
    ) -> None:
        if not isinstance(strategy_id, str) or not strategy_id.strip():
            raise ValueError("strategy_id must not be empty")
        if not isinstance(strategy_version, str) or not strategy_version.strip():
            raise ValueError("strategy_version must not be empty")
        if not isinstance(minimum_trade_notional, Decimal):
            raise TypeError("minimum_trade_notional must use Decimal")
        if not minimum_trade_notional.is_finite() or minimum_trade_notional < 0:
            raise ValueError("minimum_trade_notional must be finite and non-negative")
        self.strategy = strategy
        self.strategy_id = strategy_id
        self.strategy_version = strategy_version
        self.minimum_trade_notional = minimum_trade_notional

    def propose(
        self,
        history: Sequence[MarketBar],
        portfolio: PortfolioSnapshot,
        *,
        proposal_template: TradeProposal,
    ) -> PaperStrategyProposal:
        """Return a hold/buy/sell proposal; never approve or execute it."""
        bars = _require_history(history)
        if not isinstance(portfolio, PortfolioSnapshot):
            raise TypeError("portfolio must be a PortfolioSnapshot")
        if not isinstance(proposal_template, TradeProposal):
            raise TypeError("proposal_template must be a TradeProposal")

        latest = bars[-1]
        if portfolio.equity <= 0:
            raise ValueError("portfolio equity must be positive")
        if portfolio.base_currency != latest.currency:
            raise ValueError(
                "V1 strategy proposals require the instrument quote currency "
                "to match the portfolio base currency"
            )
        if portfolio.captured_at < latest.timestamp:
            raise ValueError("portfolio snapshot cannot predate the latest strategy bar")
        if proposal_template.instrument_id != latest.instrument_id:
            raise ValueError("proposal_template instrument does not match market history")
        if proposal_template.asset_class is not latest.asset_class:
            raise ValueError("proposal_template asset class does not match market history")
        if proposal_template.transaction_kind is not TransactionKind.SPOT:
            raise ValueError("V1 paper strategy proposals support spot transactions only")

        position = next(
            (item for item in portfolio.positions if item.instrument_id == latest.instrument_id),
            None,
        )
        if position is not None:
            if position.asset_class is not latest.asset_class:
                raise ValueError("portfolio position asset class conflicts with market history")
            if position.quote_currency != latest.currency:
                raise ValueError("portfolio position currency conflicts with market history")
            if position.marked_at != latest.timestamp:
                raise ValueError("portfolio position must be marked at the latest strategy bar")
            if position.mark_price != latest.close:
                raise ValueError("portfolio position mark price must match the latest strategy close")

        # The strategy receives an immutable copy of all observations through the signal bar.
        target_weight = _target_weight(self.strategy.target_weight(bars))
        current_value = position.market_value if position is not None else Decimal("0")
        current_weight = current_value / portfolio.equity
        target_value = portfolio.equity * target_weight
        notional_delta = target_value - current_value
        signal_at = latest.timestamp

        if abs(notional_delta) <= self.minimum_trade_notional:
            return PaperStrategyProposal(
                strategy_id=self.strategy_id,
                strategy_version=self.strategy_version,
                instrument_id=latest.instrument_id,
                signal_at=signal_at,
                action=ProposalAction.HOLD,
                current_weight=current_weight,
                target_weight=target_weight,
                notional_delta=notional_delta,
                reason="target allocation is unchanged or below the minimum trade notional",
                intent=None,
            )

        side = Side.BUY if notional_delta > 0 else Side.SELL
        quantity = abs(notional_delta) / latest.close
        if quantity <= 0:
            raise ValueError("calculated proposal quantity must be positive")

        # The caller supplies governance facts. In particular, ownership and
        # possession flags are preserved; the strategy must never invent them.
        proposal = replace(proposal_template, side=side)
        identity_payload: dict[str, object] = {
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "instrument_id": latest.instrument_id,
            "signal_at": signal_at.isoformat(),
            "bars": [
                {
                    "instrument_id": bar.instrument_id,
                    "asset_class": bar.asset_class.value,
                    "venue": bar.venue,
                    "timestamp": bar.timestamp.isoformat(),
                    "timeframe": bar.timeframe,
                    "open": str(bar.open),
                    "high": str(bar.high),
                    "low": str(bar.low),
                    "close": str(bar.close),
                    "volume": str(bar.volume),
                    "volume_unit": bar.volume_unit,
                    "currency": bar.currency,
                    "volume_type": bar.volume_type.value,
                    "source": bar.source,
                    "adjustment": bar.adjustment,
                }
                for bar in bars
            ],
            "side": side.value,
            "quantity": str(quantity),
            "quote_currency": latest.currency,
            "governance_template": {
                "asset_class": proposal.asset_class.value,
                "transaction_kind": proposal.transaction_kind.value,
                "cash_funded": proposal.cash_funded,
                "borrowed_funds": proposal.borrowed_funds,
                "leverage": proposal.leverage,
                "interest_or_swap_charge": proposal.interest_or_swap_charge,
                "short_selling": proposal.short_selling,
                "ownership_confirmed": proposal.ownership_confirmed,
                "possession_confirmed": proposal.possession_confirmed,
                "same_session_settlement": proposal.same_session_settlement,
                "fx_sarf_review_confirmed": proposal.fx_sarf_review_confirmed,
            },
        }
        fingerprint = sha256(
            json.dumps(identity_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        intent = OrderIntent(
            intent_id=f"intent-{fingerprint[:24]}",
            proposal=proposal,
            quantity=quantity,
            quote_currency=latest.currency,
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            proposed_at=signal_at,
            reference_price=latest.close,
            signal_id=f"signal-{fingerprint[:24]}",
        )
        return PaperStrategyProposal(
            strategy_id=self.strategy_id,
            strategy_version=self.strategy_version,
            instrument_id=latest.instrument_id,
            signal_at=signal_at,
            action=ProposalAction.BUY if side is Side.BUY else ProposalAction.SELL,
            current_weight=current_weight,
            target_weight=target_weight,
            notional_delta=notional_delta,
            reason="strategy target differs from the current marked allocation",
            intent=intent,
        )
