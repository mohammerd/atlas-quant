"""Provider-neutral live execution contracts.

These contracts do not contain venue credentials or network code. A trusted host
must inject a broker adapter after a human approves the exact order fingerprint.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import OrderIntent
from atlas_quant.paper.pretrade import PreTradeDecision


_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _identifier(value: str, field: str) -> None:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{field} must be a non-empty identifier")


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _positive(value: Decimal, field: str, *, allow_zero: bool = False) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field} must use Decimal")
    if not value.is_finite() or value < 0 or (not allow_zero and value == 0):
        raise ValueError(f"{field} must be finite and {'non-negative' if allow_zero else 'positive'}")


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


class ExecutionState(StrEnum):
    AWAITING_APPROVAL = "awaiting_approval"
    BLOCKED = "blocked"
    APPROVED = "approved"
    SUBMITTING = "submitting"
    UNKNOWN = "unknown"
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


class BrokerOrderStatus(StrEnum):
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    """A live spot-order proposal, not permission to submit it."""

    intent: OrderIntent
    order_type: OrderType = OrderType.MARKET
    limit_price: Decimal | None = None
    time_in_force: str = "GTC"

    def __post_init__(self) -> None:
        if not isinstance(self.intent, OrderIntent):
            raise TypeError("intent must be an OrderIntent")
        if not isinstance(self.order_type, OrderType):
            raise TypeError("order_type must be an OrderType")
        proposal = self.intent.proposal
        if proposal.transaction_kind is not TransactionKind.SPOT:
            raise ValueError("live execution V0.1 supports spot orders only")
        if (
            not proposal.cash_funded
            or proposal.borrowed_funds
            or proposal.leverage
            or proposal.interest_or_swap_charge
            or proposal.short_selling
        ):
            raise ValueError("live execution requires cash-funded, unleveraged spot orders")
        if proposal.side is Side.SELL and not proposal.ownership_confirmed:
            raise ValueError("sell orders require confirmed ownership")
        if self.order_type is OrderType.LIMIT:
            if self.limit_price is None:
                raise ValueError("limit orders require limit_price")
            _positive(self.limit_price, "limit_price")
        elif self.limit_price is not None:
            raise ValueError("market orders cannot specify limit_price")
        if self.time_in_force not in {"GTC", "IOC", "FOK"}:
            raise ValueError("time_in_force must be GTC, IOC or FOK")

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> ExecutionRequest:
        """Reconstruct a persisted request with exact Decimal and enum validation."""
        if not isinstance(payload, Mapping):
            raise TypeError("execution request payload must be an object")

        def text(value: object, field: str) -> str:
            if not isinstance(value, str) or not value:
                raise ValueError(f"{field} must be a non-empty string")
            return value

        def boolean(value: object, field: str) -> bool:
            if not isinstance(value, bool):
                raise ValueError(f"{field} must be a boolean")
            return value

        def exact_decimal(value: object, field: str, *, optional: bool = False) -> Decimal | None:
            if optional and value is None:
                return None
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a decimal string")
            try:
                parsed = Decimal(value)
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError(f"{field} must be a decimal string") from None
            if not parsed.is_finite():
                raise ValueError(f"{field} must be finite")
            return parsed

        raw_time = text(payload.get("proposed_at"), "proposed_at")
        try:
            proposed_at = datetime.fromisoformat(raw_time)
        except ValueError:
            raise ValueError("proposed_at must be an ISO timestamp") from None
        if proposed_at.tzinfo is None or proposed_at.utcoffset() is None:
            raise ValueError("proposed_at must include a timezone")

        proposal = TradeProposal(
            instrument_id=text(payload.get("instrument_id"), "instrument_id"),
            asset_class=AssetClass(text(payload.get("asset_class"), "asset_class")),
            side=Side(text(payload.get("side"), "side")),
            transaction_kind=TransactionKind(
                text(payload.get("transaction_kind"), "transaction_kind")
            ),
            cash_funded=boolean(payload.get("cash_funded"), "cash_funded"),
            borrowed_funds=boolean(payload.get("borrowed_funds"), "borrowed_funds"),
            leverage=boolean(payload.get("leverage"), "leverage"),
            interest_or_swap_charge=boolean(
                payload.get("interest_or_swap_charge"), "interest_or_swap_charge"
            ),
            short_selling=boolean(payload.get("short_selling"), "short_selling"),
            ownership_confirmed=boolean(
                payload.get("ownership_confirmed"), "ownership_confirmed"
            ),
            possession_confirmed=boolean(
                payload.get("possession_confirmed"), "possession_confirmed"
            ),
            same_session_settlement=boolean(
                payload.get("same_session_settlement"), "same_session_settlement"
            ),
            fx_sarf_review_confirmed=boolean(
                payload.get("fx_sarf_review_confirmed"), "fx_sarf_review_confirmed"
            ),
        )
        reference_price = exact_decimal(
            payload.get("reference_price"), "reference_price", optional=True
        )
        signal_id = payload.get("signal_id")
        if signal_id is not None and not isinstance(signal_id, str):
            raise ValueError("signal_id must be a string or None")
        quantity = exact_decimal(payload.get("quantity"), "quantity")
        assert quantity is not None
        intent = OrderIntent(
            intent_id=text(payload.get("intent_id"), "intent_id"),
            proposal=proposal,
            quantity=quantity,
            quote_currency=text(payload.get("quote_currency"), "quote_currency"),
            strategy_id=text(payload.get("strategy_id"), "strategy_id"),
            strategy_version=text(payload.get("strategy_version"), "strategy_version"),
            proposed_at=proposed_at,
            reference_price=reference_price,
            signal_id=signal_id,
        )
        limit_price = exact_decimal(
            payload.get("limit_price"), "limit_price", optional=True
        )
        return cls(
            intent=intent,
            order_type=OrderType(text(payload.get("order_type"), "order_type")),
            limit_price=limit_price,
            time_in_force=text(payload.get("time_in_force"), "time_in_force"),
        )

    def to_payload(self) -> dict[str, object]:
        proposal = self.intent.proposal
        intent = self.intent
        return {
            "intent_id": intent.intent_id,
            "instrument_id": proposal.instrument_id,
            "asset_class": proposal.asset_class.value,
            "side": proposal.side.value,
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
            "quantity": str(intent.quantity),
            "quote_currency": intent.quote_currency,
            "strategy_id": intent.strategy_id,
            "strategy_version": intent.strategy_version,
            "proposed_at": intent.proposed_at.isoformat(),
            "reference_price": (
                str(intent.reference_price) if intent.reference_price is not None else None
            ),
            "signal_id": intent.signal_id,
            "order_type": self.order_type.value,
            "limit_price": str(self.limit_price) if self.limit_price is not None else None,
            "time_in_force": self.time_in_force,
        }


@dataclass(frozen=True, slots=True)
class BrokerOrderReceipt:
    """Normalized broker acknowledgement or reconciliation snapshot."""

    client_order_id: str
    status: BrokerOrderStatus
    updated_at: datetime
    venue_order_id: str | None = None
    executed_quantity: Decimal = Decimal("0")
    average_price: Decimal | None = None

    def __post_init__(self) -> None:
        _identifier(self.client_order_id, "client_order_id")
        if not isinstance(self.status, BrokerOrderStatus):
            raise TypeError("status must be a BrokerOrderStatus")
        object.__setattr__(self, "updated_at", _utc(self.updated_at, "updated_at"))
        _positive(self.executed_quantity, "executed_quantity", allow_zero=True)
        if self.average_price is not None:
            _positive(self.average_price, "average_price")
        if self.executed_quantity > 0 and self.average_price is None:
            raise ValueError("a receipt with fills requires average_price")
        if self.venue_order_id is not None:
            _identifier(self.venue_order_id, "venue_order_id")

    def to_payload(self) -> dict[str, object]:
        return {
            "client_order_id": self.client_order_id,
            "status": self.status.value,
            "updated_at": self.updated_at.isoformat(),
            "venue_order_id": self.venue_order_id,
            "executed_quantity": str(self.executed_quantity),
            "average_price": str(self.average_price) if self.average_price is not None else None,
        }


@dataclass(frozen=True, slots=True)
class BrokerFee:
    """A provider-reported fee or rebate in its original asset denomination."""

    currency: str
    amount: Decimal

    def __post_init__(self) -> None:
        if (
            not isinstance(self.currency, str)
            or not self.currency.isalnum()
            or self.currency != self.currency.upper()
            or not 2 <= len(self.currency) <= 16
        ):
            raise ValueError("fee currency must be an uppercase asset code")
        if not isinstance(self.amount, Decimal) or not self.amount.is_finite():
            raise ValueError("fee amount must be a finite Decimal")

    def to_payload(self) -> dict[str, str]:
        return {"currency": self.currency, "amount": str(self.amount)}


@dataclass(frozen=True, slots=True)
class BrokerFill:
    """One immutable execution fill reported by a provider."""

    provider: str
    provider_fill_id: str
    venue_order_id: str
    client_order_id: str
    instrument_id: str
    side: Side
    quantity: Decimal
    price: Decimal
    fees: tuple[BrokerFee, ...]
    executed_at: datetime

    def __post_init__(self) -> None:
        if self.provider not in {"binance_spot", "bitget_uta"}:
            raise ValueError("provider must identify a supported Spot execution venue")
        _identifier(self.provider_fill_id, "provider_fill_id")
        _identifier(self.venue_order_id, "venue_order_id")
        _identifier(self.client_order_id, "client_order_id")
        if (
            not isinstance(self.instrument_id, str)
            or not re.fullmatch(r"[A-Z0-9]{2,20}/[A-Z0-9]{2,20}", self.instrument_id)
        ):
            raise ValueError("instrument_id must use canonical BASE/QUOTE notation")
        if not isinstance(self.side, Side):
            raise TypeError("side must be a Side")
        _positive(self.quantity, "fill quantity")
        _positive(self.price, "fill price")
        if not isinstance(self.fees, tuple) or any(
            not isinstance(fee, BrokerFee) for fee in self.fees
        ):
            raise TypeError("fees must be a tuple of BrokerFee values")
        object.__setattr__(self, "executed_at", _utc(self.executed_at, "executed_at"))

    def to_payload(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "provider_fill_id": self.provider_fill_id,
            "venue_order_id": self.venue_order_id,
            "client_order_id": self.client_order_id,
            "instrument_id": self.instrument_id,
            "side": self.side.value,
            "quantity": str(self.quantity),
            "price": str(self.price),
            "fees": [fee.to_payload() for fee in self.fees],
            "executed_at": self.executed_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class ExecutionRecord:
    order_id: str
    workspace_id: str
    intent_id: str
    client_order_id: str
    fingerprint: str
    state: ExecutionState
    request_json: str
    pretrade_json: str
    created_at: datetime
    updated_at: datetime
    approval_actor_id: str | None = None
    approved_at: datetime | None = None
    approval_expires_at: datetime | None = None
    venue_order_id: str | None = None
    receipt_json: str | None = None
    account_connection_id: str | None = None
    account_credential_fingerprint: str | None = None


def execution_fingerprint(
    request: ExecutionRequest,
    decision: PreTradeDecision,
) -> str:
    """Bind approval to the exact order and the exact deterministic gate result."""
    if decision.intent_id != request.intent.intent_id:
        raise ValueError("pre-trade decision does not belong to this intent")
    payload = {
        "request": request.to_payload(),
        "pretrade": decision.to_payload(),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
