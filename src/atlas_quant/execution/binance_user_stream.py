"""Strict Binance Spot User Data Stream protocol helpers.

The WebSocket API's signed subscription provides account-wide order, fill and
balance events. This module only builds the subscription request and normalizes
incoming JSON messages; durable persistence and gap monitoring belong to the
host worker, not to an agent or browser.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


_ASSET = re.compile(r"^[A-Z0-9]{1,20}$")
_SYMBOL = re.compile(r"^[A-Z0-9]{2,32}$")
_EVENT_TYPES = {
    "balanceUpdate",
    "eventStreamTerminated",
    "executionReport",
    "externalLockUpdate",
    "listStatus",
    "outboundAccountPosition",
    "listenKeyExpired",
}


class BinanceUserDataStreamError(ValueError):
    """A malformed, incomplete or inconsistent Binance User Data Stream message."""


@dataclass(frozen=True, slots=True)
class BinanceSpotOrderUpdate:
    """Normalized order lifecycle fields from one executionReport event."""

    symbol: str
    order_id: str
    client_order_id: str
    original_client_order_id: str | None
    side: str
    order_type: str
    execution_type: str
    order_status: str
    order_quantity: Decimal
    cumulative_filled_quantity: Decimal
    transaction_time_ms: int
    trade_id: str | None
    execution_id: str | None


@dataclass(frozen=True, slots=True)
class BinanceSpotStreamFill:
    """One trade execution emitted inside an executionReport event."""

    symbol: str
    order_id: str
    client_order_id: str
    trade_id: str
    side: str
    quantity: Decimal
    price: Decimal
    quote_quantity: Decimal
    commission: Decimal
    commission_asset: str | None
    executed_at_ms: int
    is_maker: bool


@dataclass(frozen=True, slots=True)
class BinanceSpotAccountBalance:
    """One changed asset balance from outboundAccountPosition."""

    asset: str
    free: Decimal
    locked: Decimal


@dataclass(frozen=True, slots=True)
class BinanceSpotUserDataEvent:
    """Validated event envelope with deterministic idempotency identity."""

    subscription_id: int
    event_type: str
    event_time_ms: int
    transaction_time_ms: int | None
    dedupe_key: str
    payload: dict[str, object]
    order_update: BinanceSpotOrderUpdate | None = None
    fill: BinanceSpotStreamFill | None = None
    balances: tuple[BinanceSpotAccountBalance, ...] = ()
    balance_asset: str | None = None
    balance_delta: Decimal | None = None

    @property
    def is_termination(self) -> bool:
        """Whether this message explicitly terminates the event subscription."""
        return self.event_type in {"eventStreamTerminated", "listenKeyExpired"}

    def to_payload(self) -> dict[str, object]:
        """Return a JSON-safe normalized event for an append-only event journal."""
        order = self.order_update
        fill = self.fill
        return {
            "subscription_id": self.subscription_id,
            "event_type": self.event_type,
            "event_time_ms": self.event_time_ms,
            "transaction_time_ms": self.transaction_time_ms,
            "dedupe_key": self.dedupe_key,
            "payload": self.payload,
            "order_update": (
                {
                    "symbol": order.symbol,
                    "order_id": order.order_id,
                    "client_order_id": order.client_order_id,
                    "original_client_order_id": order.original_client_order_id,
                    "side": order.side,
                    "order_type": order.order_type,
                    "execution_type": order.execution_type,
                    "order_status": order.order_status,
                    "order_quantity": str(order.order_quantity),
                    "cumulative_filled_quantity": str(order.cumulative_filled_quantity),
                    "transaction_time_ms": order.transaction_time_ms,
                    "trade_id": order.trade_id,
                    "execution_id": order.execution_id,
                }
                if order is not None else None
            ),
            "fill": (
                {
                    "symbol": fill.symbol,
                    "order_id": fill.order_id,
                    "client_order_id": fill.client_order_id,
                    "trade_id": fill.trade_id,
                    "side": fill.side,
                    "quantity": str(fill.quantity),
                    "price": str(fill.price),
                    "quote_quantity": str(fill.quote_quantity),
                    "commission": str(fill.commission),
                    "commission_asset": fill.commission_asset,
                    "executed_at_ms": fill.executed_at_ms,
                    "is_maker": fill.is_maker,
                }
                if fill is not None else None
            ),
            "balances": [
                {
                    "asset": item.asset,
                    "free": str(item.free),
                    "locked": str(item.locked),
                }
                for item in self.balances
            ],
            "balance_asset": self.balance_asset,
            "balance_delta": (
                str(self.balance_delta) if self.balance_delta is not None else None
            ),
            "is_termination": self.is_termination,
        }


def _integer(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BinanceUserDataStreamError(f"{field} must be an integer")
    if value < 0:
        raise BinanceUserDataStreamError(f"{field} must not be negative")
    return value


def _identifier(value: object, field: str) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BinanceUserDataStreamError(f"{field} is invalid")
    return str(value)


def _decimal(value: object, field: str, *, allow_zero: bool = True) -> Decimal:
    if isinstance(value, bool) or value is None or isinstance(value, float):
        raise BinanceUserDataStreamError(f"{field} must be an exact decimal string or integer")
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise BinanceUserDataStreamError(f"{field} is not a valid decimal") from None
    if not parsed.is_finite() or parsed < 0 or (not allow_zero and parsed == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise BinanceUserDataStreamError(f"{field} must be finite and {qualifier}")
    return parsed


def _signed_decimal(value: object, field: str) -> Decimal:
    if isinstance(value, bool) or value is None or isinstance(value, float):
        raise BinanceUserDataStreamError(f"{field} must be an exact decimal string or integer")
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise BinanceUserDataStreamError(f"{field} is not a valid decimal") from None
    if not parsed.is_finite():
        raise BinanceUserDataStreamError(f"{field} must be finite")
    return parsed


def _asset(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ASSET.fullmatch(value) or value != value.upper():
        raise BinanceUserDataStreamError(f"{field} must be an uppercase asset code")
    return value


def _symbol(value: object) -> str:
    if not isinstance(value, str) or not _SYMBOL.fullmatch(value) or value != value.upper():
        raise BinanceUserDataStreamError("executionReport symbol is invalid")
    return value


def _canonical_payload(payload: Mapping[str, object]) -> str:
    try:
        return json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise BinanceUserDataStreamError("event payload cannot be canonicalized") from None


def _execution_report(
    payload: dict[str, object],
) -> tuple[BinanceSpotOrderUpdate, BinanceSpotStreamFill | None, int]:
    symbol = _symbol(payload.get("s"))
    client_order_id = payload.get("c")
    if not isinstance(client_order_id, str) or not client_order_id:
        raise BinanceUserDataStreamError("executionReport client order ID is missing")
    side = payload.get("S")
    if side not in {"BUY", "SELL"}:
        raise BinanceUserDataStreamError("executionReport side is invalid")
    order_type = payload.get("o")
    execution_type = payload.get("x")
    order_status = payload.get("X")
    if not all(isinstance(item, str) and item for item in (order_type, execution_type, order_status)):
        raise BinanceUserDataStreamError("executionReport status fields are incomplete")

    order_id = _identifier(payload.get("i"), "executionReport order ID")
    order_quantity = _decimal(payload.get("q"), "executionReport order quantity")
    cumulative_quantity = _decimal(
        payload.get("z"), "executionReport cumulative filled quantity"
    )
    event_time = _integer(payload.get("E"), "executionReport event time")
    transaction_time = _integer(
        payload.get("T", event_time), "executionReport transaction time"
    )
    original_id = payload.get("C")
    if original_id is not None and not isinstance(original_id, str):
        raise BinanceUserDataStreamError("executionReport original client order ID is invalid")
    execution_id_value = payload.get("I")
    execution_id = (
        _identifier(execution_id_value, "executionReport execution ID")
        if execution_id_value is not None else None
    )
    trade_id_value = payload.get("t")
    trade_id = None
    if trade_id_value is not None and trade_id_value != -1:
        trade_id = _identifier(trade_id_value, "executionReport trade ID")

    order_update = BinanceSpotOrderUpdate(
        symbol=symbol,
        order_id=order_id,
        client_order_id=client_order_id,
        original_client_order_id=original_id,
        side=side,
        order_type=order_type,
        execution_type=execution_type,
        order_status=order_status,
        order_quantity=order_quantity,
        cumulative_filled_quantity=cumulative_quantity,
        transaction_time_ms=transaction_time,
        trade_id=trade_id,
        execution_id=execution_id,
    )
    if execution_type != "TRADE":
        return order_update, None, transaction_time

    if trade_id is None:
        raise BinanceUserDataStreamError("TRADE executionReport is missing its trade ID")
    quantity = _decimal(
        payload.get("l"), "executionReport last executed quantity", allow_zero=False
    )
    price = _decimal(
        payload.get("L"), "executionReport last executed price", allow_zero=False
    )
    quote_quantity = _decimal(
        payload.get("Y", quantity * price), "executionReport last quote quantity"
    )
    commission = _decimal(payload.get("n", "0"), "executionReport commission")
    commission_asset_raw = payload.get("N")
    commission_asset = (
        _asset(commission_asset_raw, "executionReport commission asset")
        if commission_asset_raw is not None else None
    )
    if commission > 0 and commission_asset is None:
        raise BinanceUserDataStreamError("non-zero executionReport commission has no asset")
    maker = payload.get("m")
    if not isinstance(maker, bool):
        raise BinanceUserDataStreamError("executionReport maker flag must be boolean")
    fill = BinanceSpotStreamFill(
        symbol=symbol,
        order_id=order_id,
        client_order_id=client_order_id,
        trade_id=trade_id,
        side=side,
        quantity=quantity,
        price=price,
        quote_quantity=quote_quantity,
        commission=commission,
        commission_asset=commission_asset,
        executed_at_ms=transaction_time,
        is_maker=maker,
    )
    return order_update, fill, transaction_time


def parse_binance_spot_user_data_message(
    message: str | bytes | Mapping[str, object],
) -> BinanceSpotUserDataEvent | None:
    """Parse one WebSocket API frame; return None for command acknowledgements.

    The function accepts a JSON subscription envelope with a subscriptionId
    and nested event object, or direct event dictionaries for replay fixtures.
    Acknowledgement frames have no event object and do not count as account activity.
    """
    if isinstance(message, bytes):
        try:
            decoded = message.decode("utf-8")
        except UnicodeDecodeError:
            raise BinanceUserDataStreamError("WebSocket message is not valid UTF-8") from None
        message = decoded
    if isinstance(message, str):
        try:
            envelope = json.loads(
                message,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid JSON constant")),
            )
        except (json.JSONDecodeError, ValueError):
            raise BinanceUserDataStreamError("WebSocket message is not valid JSON") from None
    else:
        envelope = message
    if not isinstance(envelope, Mapping):
        raise BinanceUserDataStreamError("WebSocket message must be a JSON object")

    candidate = envelope.get("event")
    if candidate is None:
        if "e" not in envelope:
            return None
        payload = dict(envelope)
        subscription_id = 0
    else:
        if not isinstance(candidate, Mapping):
            raise BinanceUserDataStreamError("User Data Stream event must be a JSON object")
        payload = dict(candidate)
        subscription_id = _integer(envelope.get("subscriptionId"), "subscriptionId")

    event_type = payload.get("e")
    if not isinstance(event_type, str) or event_type not in _EVENT_TYPES:
        raise BinanceUserDataStreamError("User Data Stream event type is unsupported or missing")
    event_time = _integer(payload.get("E"), "User Data Stream event time")
    transaction_time: int | None = None
    order_update: BinanceSpotOrderUpdate | None = None
    fill: BinanceSpotStreamFill | None = None
    balances: tuple[BinanceSpotAccountBalance, ...] = ()
    balance_asset: str | None = None
    balance_delta: Decimal | None = None

    if event_type == "executionReport":
        order_update, fill, transaction_time = _execution_report(payload)
    elif event_type == "outboundAccountPosition":
        transaction_time = _integer(
            payload.get("u", event_time), "outboundAccountPosition update time"
        )
        raw_balances = payload.get("B")
        if not isinstance(raw_balances, list):
            raise BinanceUserDataStreamError("outboundAccountPosition balances must be a list")
        parsed_balances: list[BinanceSpotAccountBalance] = []
        seen_assets: set[str] = set()
        for index, row in enumerate(raw_balances):
            if not isinstance(row, Mapping):
                raise BinanceUserDataStreamError(
                    f"outboundAccountPosition balance {index} is malformed"
                )
            asset = _asset(row.get("a"), f"outboundAccountPosition balance {index} asset")
            if asset in seen_assets:
                raise BinanceUserDataStreamError("outboundAccountPosition contains duplicate assets")
            seen_assets.add(asset)
            parsed_balances.append(BinanceSpotAccountBalance(
                asset=asset,
                free=_decimal(row.get("f"), f"{asset}.free"),
                locked=_decimal(row.get("l"), f"{asset}.locked"),
            ))
        balances = tuple(parsed_balances)
    elif event_type in {"balanceUpdate", "externalLockUpdate"}:
        transaction_time = _integer(payload.get("T", event_time), f"{event_type} transaction time")
        balance_asset = _asset(payload.get("a"), f"{event_type} asset")
        balance_delta = _signed_decimal(payload.get("d"), f"{event_type} delta")

    canonical = _canonical_payload(payload)
    dedupe_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    dedupe_key = f"binance_spot:{event_type}:{dedupe_digest}"
    return BinanceSpotUserDataEvent(
        subscription_id=subscription_id,
        event_type=event_type,
        event_time_ms=event_time,
        transaction_time_ms=transaction_time,
        dedupe_key=dedupe_key,
        payload=payload,
        order_update=order_update,
        fill=fill,
        balances=balances,
        balance_asset=balance_asset,
        balance_delta=balance_delta,
    )
