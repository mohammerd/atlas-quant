"""Atlas BrokerAdapter bridge for Binance Spot.

This module exposes only Spot order submission, query/reconciliation and
cancellation. It intentionally has no transfer, withdrawal, margin or futures
route. Callers must run the mandate, deterministic-risk, human-approval and
workspace-kill-switch gates before invoking this adapter.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from atlas_quant.execution.contracts import (
    BrokerOrderReceipt,
    BrokerOrderStatus,
    ExecutionRequest,
)
from atlas_quant.execution.binance_readonly import BinanceSpotClient


def _symbol(instrument_id: str) -> str:
    return instrument_id.replace("/", "").replace("-", "").upper()


def _decimal(value: object, default: str = "0") -> Decimal:
    try:
        result = Decimal(str(value if value is not None else default))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)
    return result if result.is_finite() else Decimal(default)


def _timestamp(payload: dict[str, object]) -> datetime:
    raw = payload.get("updateTime", payload.get("transactTime", payload.get("time")))
    try:
        millis = int(raw) if raw is not None else 0
        if millis > 0:
            return datetime.fromtimestamp(millis / 1000, tz=UTC)
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    return datetime.now(UTC)


def _receipt(payload: dict[str, object], *, client_order_id: str) -> BrokerOrderReceipt:
    state = str(payload.get("status", "UNKNOWN")).upper()
    status_map = {
        "NEW": BrokerOrderStatus.OPEN,
        "PARTIALLY_FILLED": BrokerOrderStatus.PARTIALLY_FILLED,
        "FILLED": BrokerOrderStatus.FILLED,
        "CANCELED": BrokerOrderStatus.CANCELLED,
        "CANCELLED": BrokerOrderStatus.CANCELLED,
        "REJECTED": BrokerOrderStatus.REJECTED,
        "EXPIRED": BrokerOrderStatus.EXPIRED,
    }
    executed = _decimal(payload.get("executedQty"))
    average: Decimal | None = None
    if executed > 0:
        quote = _decimal(payload.get("cummulativeQuoteQty"))
        if quote > 0:
            average = quote / executed
        else:
            average = _decimal(payload.get("price"))
        if average <= 0:
            raise ValueError("Binance reported an executed quantity without a valid average price")
    venue_id = payload.get("orderId")
    return BrokerOrderReceipt(
        client_order_id=client_order_id,
        venue_order_id=str(venue_id) if venue_id is not None else None,
        status=status_map.get(state, BrokerOrderStatus.UNKNOWN),
        updated_at=_timestamp(payload),
        executed_quantity=executed,
        average_price=average,
    )


class BinanceSpotBrokerAdapter:
    """Adapter implementation bound to a verified Binance Spot credential."""

    def __init__(self, client: BinanceSpotClient) -> None:
        self._client = client

    def submit_order(
        self,
        request: ExecutionRequest,
        *,
        client_order_id: str,
    ) -> BrokerOrderReceipt:
        intent = request.intent
        payload = self._client.place_spot_order(
            symbol=_symbol(intent.proposal.instrument_id),
            side=intent.proposal.side.value.upper(),
            order_type=request.order_type.value.upper(),
            quantity=str(intent.quantity),
            client_order_id=client_order_id,
            price=str(request.limit_price) if request.limit_price is not None else None,
            time_in_force=request.time_in_force,
        )
        return _receipt(payload, client_order_id=client_order_id)

    def fetch_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        payload = self._client.fetch_order_by_client_id(
            symbol=_symbol(symbol), client_order_id=client_order_id
        )
        return _receipt(payload, client_order_id=client_order_id)

    def cancel_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        payload = self._client.cancel_order_by_client_id(
            symbol=_symbol(symbol), client_order_id=client_order_id
        )
        # A cancel acknowledgement is not considered final until Query Order confirms it.
        reconciled = self._client.fetch_order_by_client_id(
            symbol=_symbol(symbol), client_order_id=client_order_id
        )
        return _receipt(reconciled or payload, client_order_id=client_order_id)
