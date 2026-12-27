"""Atlas BrokerAdapter bridge for Bitget UTA Spot.

This module calls only UTA Spot place-order, order-info and cancel-order
endpoints. It deliberately excludes margin, futures, transfers and withdrawals.
Callers must run the mandate, deterministic-risk, human-approval and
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
from atlas_quant.execution.bitget_readonly import BitgetUTAClient


def _symbol(instrument_id: str) -> str:
    return instrument_id.replace("/", "").replace("-", "").upper()


def _decimal(value: object, default: str = "0") -> Decimal:
    try:
        result = Decimal(str(value if value is not None else default))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)
    return result if result.is_finite() else Decimal(default)


def _timestamp(payload: dict[str, object]) -> datetime:
    raw = payload.get("updatedTime", payload.get("createdTime"))
    try:
        millis = int(raw) if raw is not None else 0
        if millis > 0:
            return datetime.fromtimestamp(millis / 1000, tz=UTC)
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    return datetime.now(UTC)


def _receipt(payload: dict[str, object], *, client_order_id: str) -> BrokerOrderReceipt:
    data = payload.get("data")
    if not isinstance(data, dict):
        data = payload
    raw_status = str(data.get("orderStatus", "unknown")).lower()
    status_map = {
        "live": BrokerOrderStatus.OPEN,
        "new": BrokerOrderStatus.OPEN,
        "partially_filled": BrokerOrderStatus.PARTIALLY_FILLED,
        "filled": BrokerOrderStatus.FILLED,
        "cancelled": BrokerOrderStatus.CANCELLED,
        "canceled": BrokerOrderStatus.CANCELLED,
        "rejected": BrokerOrderStatus.REJECTED,
        "expired": BrokerOrderStatus.EXPIRED,
    }
    executed = _decimal(data.get("cumExecQty"))
    average: Decimal | None = None
    if executed > 0:
        average = _decimal(data.get("avgPrice"))
        if average <= 0:
            raise ValueError("Bitget reported executed quantity without a valid average price")
    venue_id = data.get("orderId")
    return BrokerOrderReceipt(
        client_order_id=client_order_id,
        venue_order_id=str(venue_id) if venue_id is not None else None,
        status=status_map.get(raw_status, BrokerOrderStatus.UNKNOWN),
        updated_at=_timestamp(data),
        executed_quantity=executed,
        average_price=average,
    )


class BitgetUTASpotBrokerAdapter:
    """Adapter implementation bound to a verified Bitget UTA credential."""

    def __init__(self, client: BitgetUTAClient) -> None:
        self._client = client

    def submit_order(
        self,
        request: ExecutionRequest,
        *,
        client_order_id: str,
    ) -> BrokerOrderReceipt:
        intent = request.intent
        quantity = intent.quantity
        # Bitget market-buy qty is quoted in the quote asset; Atlas intents are base units.
        if (
            request.order_type.value == "market"
            and intent.proposal.side is not None
            and intent.proposal.side.value == "buy"
        ):
            if intent.reference_price is None or intent.reference_price <= 0:
                raise ValueError("Bitget market buys require a fresh positive reference price")
            quantity = intent.quantity * intent.reference_price
        payload = self._client.place_spot_order(
            symbol=_symbol(intent.proposal.instrument_id),
            side=intent.proposal.side.value,
            order_type=request.order_type.value,
            quantity=str(quantity),
            client_order_id=client_order_id,
            price=str(request.limit_price) if request.limit_price is not None else None,
            time_in_force=request.time_in_force.lower(),
        )
        # Bitget's place-order acknowledgement is not proof of a fill.
        try:
            confirmed = self._client.fetch_order_by_client_id(client_order_id=client_order_id)
        except Exception:
            return _receipt(payload, client_order_id=client_order_id)
        return _receipt(confirmed, client_order_id=client_order_id)

    def fetch_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        payload = self._client.fetch_order_by_client_id(client_order_id=client_order_id)
        return _receipt(payload, client_order_id=client_order_id)

    def cancel_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        # The cancel endpoint returns an acknowledgement; query final state after it.
        self._client.cancel_order_by_client_id(client_order_id=client_order_id)
        payload = self._client.fetch_order_by_client_id(client_order_id=client_order_id)
        return _receipt(payload, client_order_id=client_order_id)
