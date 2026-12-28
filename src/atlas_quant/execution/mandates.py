"""Deterministic constraints for human-approved strategy trading mandates.

This module authorizes an order against an already approved mandate. It does
not persist approvals, connect to a venue, or submit orders. A trusted host must
supply the verified human approval and current account/risk snapshot.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import ExecutionRequest, OrderType, execution_fingerprint
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint


def _identifier(value: str, field_name: str) -> None:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 128
        or not value.isprintable()
        or any(character.isspace() for character in value)
    ):
        raise ValueError(f"{field_name} must be a non-empty identifier without whitespace")


def _utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _decimal(
    value: Decimal,
    field_name: str,
    *,
    allow_zero: bool = False,
) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must be Decimal")
    if not value.is_finite() or value < 0 or (not allow_zero and value == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field_name} must be finite and {qualifier}")


@dataclass(frozen=True, slots=True)
class TradingMandate:
    """A bounded authority approved by one identified human operator.

    Notional and loss limits use the mandate's single quote_currency. A mandate
    is immutable: changing any field requires a new mandate and human approval.
    """

    mandate_id: str
    workspace_id: str
    strategy_id: str
    strategy_version: str
    instrument_ids: tuple[str, ...]
    allowed_sides: tuple[Side, ...]
    allowed_order_types: tuple[OrderType, ...]
    allowed_time_in_force: tuple[str, ...]
    quote_currency: str
    max_order_notional: Decimal
    max_position_notional: Decimal
    max_gross_exposure: Decimal
    max_daily_loss: Decimal
    max_slippage_bps: Decimal
    max_orders_per_day: int
    max_market_data_age_seconds: int
    max_pretrade_age_seconds: int
    valid_from: datetime
    expires_at: datetime
    approved_by: str
    approved_at: datetime
    approved_actor_type: str = "human"
    revoked_at: datetime | None = None
    account_connection_id: str | None = None
    account_credential_fingerprint: str | None = None

    def __post_init__(self) -> None:
        for field_name in (
            "mandate_id", "workspace_id", "strategy_id", "strategy_version", "approved_by"
        ):
            _identifier(getattr(self, field_name), field_name)
        if self.approved_actor_type != "human":
            raise ValueError("only a verified human can approve a trading mandate")
        if self.account_connection_id is not None:
            _identifier(self.account_connection_id, "account_connection_id")
            fingerprint = self.account_credential_fingerprint
            if (
                not isinstance(fingerprint, str)
                or len(fingerprint) != 64
                or any(char not in "0123456789abcdef" for char in fingerprint)
            ):
                raise ValueError(
                    "account-bound mandates require a lowercase SHA-256 credential fingerprint"
                )
        elif self.account_credential_fingerprint is not None:
            raise ValueError("account credential fingerprint requires an account connection")
        if not isinstance(self.instrument_ids, tuple) or not self.instrument_ids:
            raise ValueError("instrument_ids must be a non-empty tuple")
        for instrument_id in self.instrument_ids:
            _identifier(instrument_id, "instrument_id")
        if len(set(self.instrument_ids)) != len(self.instrument_ids):
            raise ValueError("instrument_ids must not contain duplicates")
        if not isinstance(self.allowed_sides, tuple) or not self.allowed_sides:
            raise ValueError("allowed_sides must be a non-empty tuple")
        if any(not isinstance(side, Side) for side in self.allowed_sides):
            raise ValueError("allowed_sides must contain unique Side values")
        if len(set(self.allowed_sides)) != len(self.allowed_sides):
            raise ValueError("allowed_sides must contain unique Side values")
        if not isinstance(self.allowed_order_types, tuple) or not self.allowed_order_types:
            raise ValueError("allowed_order_types must be a non-empty tuple")
        if any(not isinstance(order_type, OrderType) for order_type in self.allowed_order_types):
            raise ValueError("allowed_order_types must contain unique OrderType values")
        if len(set(self.allowed_order_types)) != len(self.allowed_order_types):
            raise ValueError("allowed_order_types must contain unique OrderType values")
        if not isinstance(self.allowed_time_in_force, tuple) or not self.allowed_time_in_force:
            raise ValueError("allowed_time_in_force must be a non-empty tuple")
        if any(
            not isinstance(value, str) or value not in {"GTC", "IOC", "FOK"}
            for value in self.allowed_time_in_force
        ):
            raise ValueError("allowed_time_in_force must contain unique supported values")
        if len(set(self.allowed_time_in_force)) != len(self.allowed_time_in_force):
            raise ValueError("allowed_time_in_force must contain unique supported values")
        if (
            not isinstance(self.quote_currency, str)
            or not self.quote_currency.isalnum()
            or self.quote_currency != self.quote_currency.upper()
            or not 2 <= len(self.quote_currency) <= 12
        ):
            raise ValueError("quote_currency must be an uppercase currency or asset code")
        for field_name in (
            "max_order_notional",
            "max_position_notional",
            "max_gross_exposure",
            "max_daily_loss",
        ):
            _decimal(getattr(self, field_name), field_name)
        _decimal(self.max_slippage_bps, "max_slippage_bps", allow_zero=True)
        for field_name in (
            "max_orders_per_day",
            "max_market_data_age_seconds",
            "max_pretrade_age_seconds",
        ):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{field_name} must be a positive integer")

        valid_from = _utc(self.valid_from, "valid_from")
        expires_at = _utc(self.expires_at, "expires_at")
        approved_at = _utc(self.approved_at, "approved_at")
        if expires_at <= valid_from:
            raise ValueError("expires_at must be later than valid_from")
        if approved_at < valid_from or approved_at >= expires_at:
            raise ValueError("approved_at must be inside the mandate validity window")
        object.__setattr__(self, "valid_from", valid_from)
        object.__setattr__(self, "expires_at", expires_at)
        object.__setattr__(self, "approved_at", approved_at)
        if self.revoked_at is not None:
            revoked_at = _utc(self.revoked_at, "revoked_at")
            if revoked_at < approved_at:
                raise ValueError("revoked_at cannot precede approval")
            object.__setattr__(self, "revoked_at", revoked_at)

    @property
    def fingerprint(self) -> str:
        """Return the stable SHA-256 identity of all mandate terms and approval."""
        payload = {
            "mandate_id": self.mandate_id,
            "workspace_id": self.workspace_id,
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "instrument_ids": list(self.instrument_ids),
            "allowed_sides": [side.value for side in self.allowed_sides],
            "allowed_order_types": [order_type.value for order_type in self.allowed_order_types],
            "allowed_time_in_force": list(self.allowed_time_in_force),
            "quote_currency": self.quote_currency,
            "max_order_notional": str(self.max_order_notional),
            "max_position_notional": str(self.max_position_notional),
            "max_gross_exposure": str(self.max_gross_exposure),
            "max_daily_loss": str(self.max_daily_loss),
            "max_slippage_bps": str(self.max_slippage_bps),
            "max_orders_per_day": self.max_orders_per_day,
            "max_market_data_age_seconds": self.max_market_data_age_seconds,
            "max_pretrade_age_seconds": self.max_pretrade_age_seconds,
            "valid_from": self.valid_from.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "approved_by": self.approved_by,
            "approved_actor_type": self.approved_actor_type,
            "approved_at": self.approved_at.isoformat(),
        }
        # Preserve the identity of legacy audit records; account scope enters the
        # fingerprint only for newly account-bound mandates.
        if self.account_connection_id is not None:
            payload["account_connection_id"] = self.account_connection_id
            payload["account_credential_fingerprint"] = self.account_credential_fingerprint
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class MandateAccountSnapshot:
    """Fresh host-read account and market snapshot for one order evaluation.

    All notional balances, daily loss and exposures must be denominated in the
    mandate's quote currency. daily_loss and orders_today are optional only so a
    host can represent unavailable history explicitly; missing history blocks
    authorization and must never be replaced with zero.
    """

    quote_currency: str
    current_price: Decimal
    market_data_at: datetime
    available_quote_balance: Decimal
    current_position_notional: Decimal
    current_gross_exposure: Decimal
    daily_loss: Decimal | None
    orders_today: int | None
    account_connection_id: str | None = None
    account_credential_fingerprint: str | None = None
    available_position_notional: Decimal | None = None

    def __post_init__(self) -> None:
        if self.account_connection_id is not None:
            _identifier(self.account_connection_id, "snapshot.account_connection_id")
        if self.account_credential_fingerprint is not None and (
            not isinstance(self.account_credential_fingerprint, str)
            or len(self.account_credential_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in self.account_credential_fingerprint)
        ):
            raise ValueError("snapshot account credential fingerprint must be lowercase SHA-256")
        if (self.account_connection_id is None) != (self.account_credential_fingerprint is None):
            raise ValueError("snapshot account connection and credential fingerprint must be supplied together")
        if (
            not isinstance(self.quote_currency, str)
            or not self.quote_currency.isalnum()
            or self.quote_currency != self.quote_currency.upper()
            or not 2 <= len(self.quote_currency) <= 12
        ):
            raise ValueError("snapshot quote_currency must be an uppercase currency or asset code")
        _decimal(self.current_price, "current_price")
        for field_name in (
            "available_quote_balance",
            "current_position_notional",
            "current_gross_exposure",
        ):
            _decimal(getattr(self, field_name), field_name, allow_zero=True)
        if self.daily_loss is not None:
            _decimal(self.daily_loss, "daily_loss", allow_zero=True)
        if self.available_position_notional is not None:
            _decimal(
                self.available_position_notional,
                "available_position_notional",
                allow_zero=True,
            )
            if self.available_position_notional > self.current_position_notional:
                raise ValueError(
                    "available_position_notional cannot exceed current_position_notional"
                )
        object.__setattr__(self, "market_data_at", _utc(self.market_data_at, "market_data_at"))
        if self.orders_today is not None:
            if isinstance(self.orders_today, bool) or not isinstance(self.orders_today, int):
                raise TypeError("orders_today must be an integer or None")
            if self.orders_today < 0:
                raise ValueError("orders_today must not be negative")


@dataclass(frozen=True, slots=True)
class MandateAuthorization:
    """Auditable deterministic result of checking one proposed order."""

    mandate_id: str
    mandate_fingerprint: str
    intent_fingerprint: str
    request_fingerprint: str
    evaluated_at: datetime
    allowed: bool
    rejection_codes: tuple[str, ...]
    order_notional: Decimal
    estimated_slippage_bps: Decimal | None
    account_connection_id: str | None = None
    account_credential_fingerprint: str | None = None


def authorize_mandated_order(
    mandate: TradingMandate,
    request: ExecutionRequest,
    pretrade: PreTradeDecision,
    snapshot: MandateAccountSnapshot,
    *,
    workspace_id: str,
    now: datetime,
    account_connection_id: str | None = None,
) -> MandateAuthorization:
    """Authorize one strategy order within a human-approved mandate.

    This is a policy decision only. It is intentionally separate from the
    existing per-order human-approval execution service until persistent
    mandate storage, approval audit, venue reconciliation and live accounting
    are implemented.
    """
    if not isinstance(mandate, TradingMandate):
        raise TypeError("mandate must be a TradingMandate")
    if not isinstance(request, ExecutionRequest):
        raise TypeError("request must be an ExecutionRequest")
    if not isinstance(pretrade, PreTradeDecision):
        raise TypeError("pretrade must be a PreTradeDecision")
    if not isinstance(snapshot, MandateAccountSnapshot):
        raise TypeError("snapshot must be a MandateAccountSnapshot")
    _identifier(workspace_id, "workspace_id")
    evaluated_at = _utc(now, "now")
    intent = request.intent
    proposal = intent.proposal
    rejections: list[str] = []

    if workspace_id != mandate.workspace_id:
        rejections.append("WORKSPACE_MISMATCH")
    if mandate.revoked_at is not None and mandate.revoked_at <= evaluated_at:
        rejections.append("MANDATE_REVOKED")
    if evaluated_at < mandate.valid_from or evaluated_at >= mandate.expires_at:
        rejections.append("MANDATE_OUTSIDE_VALIDITY")
    if intent.strategy_id != mandate.strategy_id:
        rejections.append("STRATEGY_MISMATCH")
    if intent.strategy_version != mandate.strategy_version:
        rejections.append("STRATEGY_VERSION_MISMATCH")
    if proposal.instrument_id not in mandate.instrument_ids:
        rejections.append("INSTRUMENT_NOT_ALLOWED")
    if intent.quote_currency != mandate.quote_currency:
        rejections.append("QUOTE_CURRENCY_MISMATCH")
    if proposal.side not in mandate.allowed_sides:
        rejections.append("ORDER_SIDE_NOT_ALLOWED")
    if request.order_type not in mandate.allowed_order_types:
        rejections.append("ORDER_TYPE_NOT_ALLOWED")
    if request.time_in_force not in mandate.allowed_time_in_force:
        rejections.append("TIME_IN_FORCE_NOT_ALLOWED")
    if snapshot.quote_currency != mandate.quote_currency:
        rejections.append("ACCOUNT_SNAPSHOT_CURRENCY_MISMATCH")
    if account_connection_id is not None:
        _identifier(account_connection_id, "account_connection_id")
    if mandate.account_connection_id is not None:
        if account_connection_id is None:
            rejections.append("ACCOUNT_CONNECTION_REQUIRED")
        elif account_connection_id != mandate.account_connection_id:
            rejections.append("ACCOUNT_CONNECTION_MISMATCH")
        if snapshot.account_connection_id is None:
            rejections.append("ACCOUNT_SNAPSHOT_CONNECTION_REQUIRED")
        elif snapshot.account_connection_id != mandate.account_connection_id:
            rejections.append("ACCOUNT_SNAPSHOT_CONNECTION_MISMATCH")
        if snapshot.account_credential_fingerprint is None:
            rejections.append("ACCOUNT_SNAPSHOT_CREDENTIAL_REQUIRED")
        elif snapshot.account_credential_fingerprint != mandate.account_credential_fingerprint:
            rejections.append("ACCOUNT_SNAPSHOT_CREDENTIAL_MISMATCH")
    elif (
        account_connection_id is not None
        or snapshot.account_connection_id is not None
        or snapshot.account_credential_fingerprint is not None
    ):
        rejections.append("MANDATE_NOT_ACCOUNT_BOUND")

    expected_intent_fingerprint = order_intent_fingerprint(intent)
    try:
        request_fingerprint = execution_fingerprint(request, pretrade)
    except ValueError:
        request_fingerprint = hashlib.sha256(
            json.dumps(request.to_payload(), sort_keys=True, separators=(",", ":"), allow_nan=False)
            .encode("utf-8")
        ).hexdigest()
    if (
        pretrade.intent_id != intent.intent_id
        or pretrade.intent_fingerprint != expected_intent_fingerprint
    ):
        rejections.append("PRETRADE_INTENT_MISMATCH")
    if not pretrade.allowed:
        rejections.append("PRETRADE_BLOCKED")
    pretrade_age = evaluated_at - pretrade.evaluated_at
    if (
        pretrade_age.total_seconds() < 0
        or pretrade_age.total_seconds() > mandate.max_pretrade_age_seconds
    ):
        rejections.append("PRETRADE_STALE")

    data_age = evaluated_at - snapshot.market_data_at
    if (
        data_age.total_seconds() < 0
        or data_age.total_seconds() > mandate.max_market_data_age_seconds
    ):
        rejections.append("MARKET_DATA_STALE")

    reference_price = intent.reference_price
    estimated_slippage: Decimal | None
    if reference_price is None or not reference_price.is_finite() or reference_price <= 0:
        rejections.append("REFERENCE_PRICE_MISSING")
        estimated_slippage = None
    else:
        estimated_slippage = (
            abs(snapshot.current_price - reference_price) / reference_price * Decimal("10000")
        )
        if estimated_slippage > mandate.max_slippage_bps:
            rejections.append("PRICE_DEVIATION_EXCEEDED")

    execution_reference = (
        request.limit_price
        if request.order_type is OrderType.LIMIT
        else snapshot.current_price
    )
    order_notional = intent.quantity * execution_reference
    if request.order_type is OrderType.LIMIT and request.limit_price is not None:
        limit_deviation = (
            abs(request.limit_price - snapshot.current_price)
            / snapshot.current_price
            * Decimal("10000")
        )
        if limit_deviation > mandate.max_slippage_bps:
            rejections.append("LIMIT_PRICE_DEVIATION_EXCEEDED")
    if order_notional > mandate.max_order_notional:
        rejections.append("MAX_ORDER_NOTIONAL_EXCEEDED")
    if snapshot.daily_loss is None:
        rejections.append("DAILY_LOSS_EVIDENCE_UNAVAILABLE")
    elif snapshot.daily_loss >= mandate.max_daily_loss:
        rejections.append("DAILY_LOSS_LIMIT_REACHED")
    if snapshot.orders_today is None:
        rejections.append("DAILY_ORDER_COUNT_EVIDENCE_UNAVAILABLE")
    elif snapshot.orders_today >= mandate.max_orders_per_day:
        rejections.append("DAILY_ORDER_LIMIT_REACHED")

    if proposal.side is Side.BUY:
        if snapshot.available_quote_balance < order_notional:
            rejections.append("INSUFFICIENT_AVAILABLE_BALANCE")
        projected_position = snapshot.current_position_notional + order_notional
        projected_gross = snapshot.current_gross_exposure + order_notional
        if projected_position > mandate.max_position_notional:
            rejections.append("MAX_POSITION_NOTIONAL_EXCEEDED")
        if projected_gross > mandate.max_gross_exposure:
            rejections.append("MAX_GROSS_EXPOSURE_EXCEEDED")
    else:
        sellable_position = (
            snapshot.available_position_notional
            if snapshot.available_position_notional is not None
            else snapshot.current_position_notional
        )
        if sellable_position < order_notional:
            rejections.append("SELL_EXCEEDS_CONFIRMED_POSITION")

    return MandateAuthorization(
        mandate_id=mandate.mandate_id,
        mandate_fingerprint=mandate.fingerprint,
        intent_fingerprint=expected_intent_fingerprint,
        request_fingerprint=request_fingerprint,
        evaluated_at=evaluated_at,
        allowed=not rejections,
        rejection_codes=tuple(dict.fromkeys(rejections)),
        order_notional=order_notional,
        estimated_slippage_bps=estimated_slippage,
        account_connection_id=snapshot.account_connection_id,
        account_credential_fingerprint=snapshot.account_credential_fingerprint,
    )
