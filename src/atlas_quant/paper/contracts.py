"""Immutable, validated domain contracts for Atlas paper trading.

The contracts deliberately describe a paper-only workflow. A strategy can
create an OrderIntent, but it cannot approve, route or execute that intent.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.models import AssetClass


_CURRENCY_PATTERN = re.compile(r"^[A-Z0-9]{2,12}$")


def _require_text(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty")


def _require_identifier(value: str, field_name: str) -> None:
    _require_text(value, field_name)
    if any(character.isspace() for character in value):
        raise ValueError(f"{field_name} must not contain whitespace")


def _require_currency(value: str, field_name: str) -> None:
    _require_text(value, field_name)
    if not _CURRENCY_PATTERN.fullmatch(value):
        raise ValueError(f"{field_name} must be an uppercase currency or asset code")


def _require_decimal(value: Decimal, field_name: str, *, allow_zero: bool) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must use Decimal; binary floats are not accepted")
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if value < 0 or (not allow_zero and value == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field_name} must be {qualifier}")


def _normalize_timestamp(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")


class PaperOrderStatus(StrEnum):
    PENDING_REVIEW = "pending_review"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"


class RiskOutcome(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """A strategy or authorised user proposal; never an executable broker order."""

    intent_id: str
    proposal: TradeProposal
    quantity: Decimal
    quote_currency: str
    strategy_id: str
    strategy_version: str
    proposed_at: datetime
    reference_price: Decimal | None = None
    signal_id: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.intent_id, "intent_id")
        _require_identifier(self.strategy_id, "strategy_id")
        _require_text(self.strategy_version, "strategy_version")
        if not isinstance(self.proposal, TradeProposal):
            raise TypeError("proposal must be a TradeProposal")
        _require_identifier(self.proposal.instrument_id, "proposal.instrument_id")
        if not isinstance(self.proposal.asset_class, AssetClass):
            raise TypeError("proposal.asset_class must be an AssetClass")
        if not isinstance(self.proposal.side, Side):
            raise TypeError("proposal.side must be a Side")
        if not isinstance(self.proposal.transaction_kind, TransactionKind):
            raise TypeError("proposal.transaction_kind must be a TransactionKind")
        _require_decimal(self.quantity, "quantity", allow_zero=False)
        _require_currency(self.quote_currency, "quote_currency")
        object.__setattr__(
            self, "proposed_at", _normalize_timestamp(self.proposed_at, "proposed_at")
        )
        if self.reference_price is not None:
            _require_decimal(self.reference_price, "reference_price", allow_zero=False)
        if self.signal_id is not None:
            _require_identifier(self.signal_id, "signal_id")


@dataclass(frozen=True, slots=True)
class PaperOrder:
    """Validated snapshot of a simulated order lifecycle state."""

    order_id: str
    intent: OrderIntent
    status: PaperOrderStatus
    submitted_at: datetime
    updated_at: datetime
    filled_quantity: Decimal = Decimal("0")
    average_fill_price: Decimal | None = None
    rejection_code: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.order_id, "order_id")
        if not isinstance(self.intent, OrderIntent):
            raise TypeError("intent must be an OrderIntent")
        if not isinstance(self.status, PaperOrderStatus):
            raise TypeError("status must be a PaperOrderStatus")
        submitted = _normalize_timestamp(self.submitted_at, "submitted_at")
        updated = _normalize_timestamp(self.updated_at, "updated_at")
        if updated < submitted:
            raise ValueError("updated_at cannot be earlier than submitted_at")
        object.__setattr__(self, "submitted_at", submitted)
        object.__setattr__(self, "updated_at", updated)

        _require_decimal(self.filled_quantity, "filled_quantity", allow_zero=True)
        if self.filled_quantity > self.intent.quantity:
            raise ValueError("filled_quantity cannot exceed the intent quantity")

        if self.average_fill_price is not None:
            _require_decimal(
                self.average_fill_price, "average_fill_price", allow_zero=False
            )

        if self.rejection_code is not None:
            _require_identifier(self.rejection_code, "rejection_code")

        if self.status is PaperOrderStatus.PENDING_REVIEW:
            self._require_unfilled_without_rejection()
        elif self.status is PaperOrderStatus.ACCEPTED:
            self._require_unfilled_without_rejection()
        elif self.status is PaperOrderStatus.REJECTED:
            if self.filled_quantity != 0 or self.average_fill_price is not None:
                raise ValueError("a rejected order cannot contain fills")
            if self.rejection_code is None:
                raise ValueError("a rejected order requires a rejection_code")
        elif self.status is PaperOrderStatus.PARTIALLY_FILLED:
            if not 0 < self.filled_quantity < self.intent.quantity:
                raise ValueError("partially filled order quantity must be between zero and intent quantity")
            if self.average_fill_price is None:
                raise ValueError("a partially filled order requires an average_fill_price")
            if self.rejection_code is not None:
                raise ValueError("a partially filled order cannot have a rejection_code")
        elif self.status is PaperOrderStatus.FILLED:
            if self.filled_quantity != self.intent.quantity:
                raise ValueError("a filled order must match the full intent quantity")
            if self.average_fill_price is None:
                raise ValueError("a filled order requires an average_fill_price")
            if self.rejection_code is not None:
                raise ValueError("a filled order cannot have a rejection_code")
        elif self.status is PaperOrderStatus.CANCELLED:
            if self.filled_quantity == self.intent.quantity:
                raise ValueError("a fully filled order cannot have cancelled status")
            if self.filled_quantity == 0 and self.average_fill_price is not None:
                raise ValueError("an unfilled cancelled order cannot have an average_fill_price")
            if self.filled_quantity > 0 and self.average_fill_price is None:
                raise ValueError("a partially filled cancelled order requires an average_fill_price")
            if self.rejection_code is not None:
                raise ValueError("a cancelled order cannot have a rejection_code")

    def _require_unfilled_without_rejection(self) -> None:
        if self.filled_quantity != 0 or self.average_fill_price is not None:
            raise ValueError(f"{self.status.value} order cannot contain fills")
        if self.rejection_code is not None:
            raise ValueError(f"{self.status.value} order cannot have a rejection_code")


@dataclass(frozen=True, slots=True)
class PaperFill:
    """One simulated fill. The execution price is the price after slippage."""

    fill_id: str
    order_id: str
    intent_id: str
    instrument_id: str
    side: Side
    quantity: Decimal
    price: Decimal
    quote_currency: str
    fee_amount: Decimal
    fee_currency: str
    slippage_bps: Decimal
    filled_at: datetime

    def __post_init__(self) -> None:
        for field_name in ("fill_id", "order_id", "intent_id", "instrument_id"):
            _require_identifier(getattr(self, field_name), field_name)
        if not isinstance(self.side, Side):
            raise TypeError("side must be a Side")
        _require_decimal(self.quantity, "quantity", allow_zero=False)
        _require_decimal(self.price, "price", allow_zero=False)
        _require_currency(self.quote_currency, "quote_currency")
        _require_decimal(self.fee_amount, "fee_amount", allow_zero=True)
        _require_currency(self.fee_currency, "fee_currency")
        if self.fee_currency != self.quote_currency:
            raise ValueError("V1 paper fills require fees to be denominated in quote_currency")
        _require_decimal(self.slippage_bps, "slippage_bps", allow_zero=True)
        object.__setattr__(self, "filled_at", _normalize_timestamp(self.filled_at, "filled_at"))

    @property
    def gross_notional(self) -> Decimal:
        return self.quantity * self.price

    @property
    def total_cash_debit(self) -> Decimal:
        """Buy-side notional plus fee; sell-side proceeds are handled by the ledger."""
        return self.gross_notional + self.fee_amount


@dataclass(frozen=True, slots=True)
class CashBalance:
    """A single-currency cash balance with funds reserved from new orders."""

    currency: str
    settled_amount: Decimal
    reserved_amount: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        _require_currency(self.currency, "currency")
        _require_decimal(self.settled_amount, "settled_amount", allow_zero=True)
        _require_decimal(self.reserved_amount, "reserved_amount", allow_zero=True)
        if self.reserved_amount > self.settled_amount:
            raise ValueError("reserved_amount cannot exceed settled_amount")

    @property
    def available_amount(self) -> Decimal:
        return self.settled_amount - self.reserved_amount


@dataclass(frozen=True, slots=True)
class DividendReceivable:
    """An unpaid gross cash dividend entitlement accrued to an owned position."""

    source: str
    event_id: str
    instrument_id: str
    ex_date: date
    payment_date: date
    entitled_quantity: Decimal
    gross_amount_per_share: Decimal
    amount: Decimal
    currency: str
    accrued_at: datetime

    def __post_init__(self) -> None:
        _require_text(self.source, "source")
        _require_identifier(self.event_id, "event_id")
        _require_identifier(self.instrument_id, "instrument_id")
        for field_name in ("ex_date", "payment_date"):
            value = getattr(self, field_name)
            if not isinstance(value, date) or isinstance(value, datetime):
                raise TypeError(f"{field_name} must be a date")
        if self.payment_date < self.ex_date:
            raise ValueError("payment_date cannot be earlier than ex_date")
        _require_decimal(self.entitled_quantity, "entitled_quantity", allow_zero=False)
        _require_decimal(
            self.gross_amount_per_share, "gross_amount_per_share", allow_zero=False
        )
        _require_decimal(self.amount, "amount", allow_zero=False)
        if self.amount != self.entitled_quantity * self.gross_amount_per_share:
            raise ValueError("amount must equal entitled_quantity times gross_amount_per_share")
        _require_currency(self.currency, "currency")
        object.__setattr__(
            self, "accrued_at", _normalize_timestamp(self.accrued_at, "accrued_at")
        )


@dataclass(frozen=True, slots=True)
class Position:
    """An open long position marked in its quote currency."""

    instrument_id: str
    asset_class: AssetClass
    quantity: Decimal
    average_entry_price: Decimal
    mark_price: Decimal
    quote_currency: str
    marked_at: datetime
    total_cost_basis: Decimal | None = None
    available_quantity: Decimal | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.instrument_id, "instrument_id")
        if not isinstance(self.asset_class, AssetClass):
            raise TypeError("asset_class must be an AssetClass")
        _require_decimal(self.quantity, "quantity", allow_zero=False)
        _require_decimal(self.average_entry_price, "average_entry_price", allow_zero=False)
        _require_decimal(self.mark_price, "mark_price", allow_zero=False)
        if self.total_cost_basis is not None:
            _require_decimal(self.total_cost_basis, "total_cost_basis", allow_zero=False)
        if self.available_quantity is None:
            object.__setattr__(self, "available_quantity", self.quantity)
        else:
            _require_decimal(self.available_quantity, "available_quantity", allow_zero=False)
            if self.available_quantity > self.quantity:
                raise ValueError("available_quantity cannot exceed total position quantity")
        _require_currency(self.quote_currency, "quote_currency")
        object.__setattr__(self, "marked_at", _normalize_timestamp(self.marked_at, "marked_at"))

    @property
    def cost_basis(self) -> Decimal:
        if self.total_cost_basis is not None:
            return self.total_cost_basis
        return self.quantity * self.average_entry_price

    @property
    def market_value(self) -> Decimal:
        return self.quantity * self.mark_price

    @property
    def unrealized_pnl(self) -> Decimal:
        return self.market_value - self.cost_basis


@dataclass(frozen=True, slots=True)
class PortfolioSnapshot:
    """Immutable portfolio valuation snapshot; values are in base_currency."""

    snapshot_id: str
    captured_at: datetime
    base_currency: str
    cash_balances: tuple[CashBalance, ...]
    positions: tuple[Position, ...]
    equity: Decimal
    gross_exposure: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    dividend_receivables: tuple[DividendReceivable, ...] = ()

    def __post_init__(self) -> None:
        _require_identifier(self.snapshot_id, "snapshot_id")
        object.__setattr__(
            self, "captured_at", _normalize_timestamp(self.captured_at, "captured_at")
        )
        _require_currency(self.base_currency, "base_currency")
        if not isinstance(self.cash_balances, tuple):
            raise TypeError("cash_balances must be an immutable tuple")
        if not isinstance(self.positions, tuple):
            raise TypeError("positions must be an immutable tuple")
        if not isinstance(self.dividend_receivables, tuple):
            raise TypeError("dividend_receivables must be an immutable tuple")
        if any(not isinstance(item, CashBalance) for item in self.cash_balances):
            raise TypeError("cash_balances must contain CashBalance records")
        if any(not isinstance(item, Position) for item in self.positions):
            raise TypeError("positions must contain Position records")
        if any(
            not isinstance(item, DividendReceivable) for item in self.dividend_receivables
        ):
            raise TypeError("dividend_receivables must contain DividendReceivable records")
        receivable_ids = [
            (item.source, item.event_id) for item in self.dividend_receivables
        ]
        if len(receivable_ids) != len(set(receivable_ids)):
            raise ValueError("dividend_receivables cannot contain duplicate source event IDs")
        if any(item.accrued_at > self.captured_at for item in self.dividend_receivables):
            raise ValueError("dividend receivables cannot be accrued after snapshot capture")
        cash_currencies = [item.currency for item in self.cash_balances]
        if len(cash_currencies) != len(set(cash_currencies)):
            raise ValueError("cash_balances cannot contain duplicate currencies")
        instruments = [item.instrument_id for item in self.positions]
        if len(instruments) != len(set(instruments)):
            raise ValueError("positions cannot contain duplicate instruments")
        _require_decimal(self.equity, "equity", allow_zero=True)
        _require_decimal(self.gross_exposure, "gross_exposure", allow_zero=True)
        if not isinstance(self.realized_pnl, Decimal) or not self.realized_pnl.is_finite():
            raise ValueError("realized_pnl must be a finite Decimal")
        if not isinstance(self.unrealized_pnl, Decimal) or not self.unrealized_pnl.is_finite():
            raise ValueError("unrealized_pnl must be a finite Decimal")


@dataclass(frozen=True, slots=True)
class RiskDecision:
    """Recorded result of an independent pre-trade risk evaluation."""

    decision_id: str
    intent_id: str
    outcome: RiskOutcome
    evaluated_at: datetime
    policy_version: str
    applied_rules: tuple[str, ...]
    rejection_codes: tuple[str, ...]
    explanation: str

    def __post_init__(self) -> None:
        _require_identifier(self.decision_id, "decision_id")
        _require_identifier(self.intent_id, "intent_id")
        if not isinstance(self.outcome, RiskOutcome):
            raise TypeError("outcome must be a RiskOutcome")
        object.__setattr__(
            self, "evaluated_at", _normalize_timestamp(self.evaluated_at, "evaluated_at")
        )
        _require_text(self.policy_version, "policy_version")
        _require_text(self.explanation, "explanation")
        if not isinstance(self.applied_rules, tuple) or not isinstance(self.rejection_codes, tuple):
            raise TypeError("applied_rules and rejection_codes must be immutable tuples")
        if not all(isinstance(item, str) and item.strip() for item in self.applied_rules):
            raise ValueError("applied_rules entries must not be empty")
        if not all(isinstance(item, str) and item.strip() for item in self.rejection_codes):
            raise ValueError("rejection_codes entries must not be empty")
        if len(self.applied_rules) != len(set(self.applied_rules)):
            raise ValueError("applied_rules cannot contain duplicates")
        if len(self.rejection_codes) != len(set(self.rejection_codes)):
            raise ValueError("rejection_codes cannot contain duplicates")
        if self.outcome is RiskOutcome.APPROVED and self.rejection_codes:
            raise ValueError("an approved risk decision cannot contain rejection_codes")
        if self.outcome is RiskOutcome.REJECTED and not self.rejection_codes:
            raise ValueError("a rejected risk decision requires at least one rejection_code")


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """Immutable audit record with a JSON-object payload."""

    event_id: str
    aggregate_type: str
    aggregate_id: str
    event_type: str
    occurred_at: datetime
    actor: str
    source: str
    payload_json: str
    schema_version: str = "1"

    def __post_init__(self) -> None:
        for field_name in ("event_id", "aggregate_type", "aggregate_id", "event_type"):
            _require_identifier(getattr(self, field_name), field_name)
        _require_text(self.actor, "actor")
        _require_text(self.source, "source")
        _require_text(self.schema_version, "schema_version")
        object.__setattr__(
            self, "occurred_at", _normalize_timestamp(self.occurred_at, "occurred_at")
        )
        if not isinstance(self.payload_json, str):
            raise TypeError("payload_json must be a JSON string")
        try:
            payload: Any = json.loads(self.payload_json, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, ValueError) as exc:
            raise ValueError("payload_json must contain valid standard JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("payload_json must encode a JSON object")
