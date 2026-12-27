"""Atlas BrokerAdapter bridge for Binance Spot.

This module exposes only Spot order submission, query/reconciliation and
cancellation. It intentionally has no transfer, withdrawal, margin or futures
route. Callers must run the mandate, deterministic-risk, human-approval and
workspace-kill-switch gates before invoking this adapter.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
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

    def __init__(
        self,
        client: BinanceSpotClient,
        *,
        account_connection_id: str | None = None,
        account_credential_fingerprint: str | None = None,
    ) -> None:
        self._client = client
        self.account_connection_id = account_connection_id
        self.account_credential_fingerprint = account_credential_fingerprint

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

    def fetch_fills(
        self,
        *,
        client_order_id: str,
        venue_order_id: str,
        symbol: str,
    ) -> tuple[BrokerFill, ...]:
        """Read exact Binance Spot executions and preserve each fee denomination."""
        try:
            numeric_order_id = int(venue_order_id)
        except (TypeError, ValueError):
            raise ValueError("Binance venue_order_id must be numeric") from None
        if numeric_order_id <= 0:
            raise ValueError("Binance venue_order_id must be positive")
        result: list[BrokerFill] = []
        seen_fill_ids: set[str] = set()
        instrument_id = symbol.replace("-", "/").upper()
        from_id: int | None = None
        for page_number in range(20):
            rows = self._client.fetch_my_trades(
                _symbol(symbol),
                limit=1000,
                order_id=numeric_order_id,
                from_id=from_id,
            )
            if not rows:
                return tuple(result)
            for row in rows:
                if str(row.get("orderId")) != str(numeric_order_id):
                    raise ValueError("Binance returned a fill for a different order")
                raw_id = row.get("id")
                if raw_id is None:
                    raise ValueError("Binance fill omitted its trade ID")
                try:
                    trade_id = int(raw_id)
                    quantity = Decimal(str(row["qty"]))
                    price = Decimal(str(row["price"]))
                    fee_amount = Decimal(str(row.get("commission", "0")))
                    timestamp_ms = int(row["time"])
                except (KeyError, InvalidOperation, TypeError, ValueError):
                    raise ValueError("Binance returned an invalid fill record") from None
                fill_id = str(trade_id)
                if fill_id in seen_fill_ids:
                    raise ValueError("Binance repeated a trade ID while paginating fills")
                if from_id is not None and trade_id < from_id:
                    raise ValueError("Binance returned a trade older than the requested page cursor")
                if not isinstance(row.get("isBuyer"), bool):
                    raise ValueError("Binance fill omitted its buyer/seller side")
                fees: tuple[BrokerFee, ...] = ()
                if fee_amount != 0:
                    fee_asset = row.get("commissionAsset")
                    if not isinstance(fee_asset, str) or not fee_asset:
                        raise ValueError("Binance fee amount omitted its fee asset")
                    fees = (BrokerFee(currency=fee_asset.upper(), amount=fee_amount),)
                result.append(BrokerFill(
                    provider="binance_spot",
                    provider_fill_id=fill_id,
                    venue_order_id=str(numeric_order_id),
                    client_order_id=client_order_id,
                    instrument_id=instrument_id,
                    side=Side.BUY if row["isBuyer"] else Side.SELL,
                    quantity=quantity,
                    price=price,
                    fees=fees,
                    executed_at=datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC),
                ))
                seen_fill_ids.add(fill_id)
            if len(rows) < 1000:
                return tuple(result)
            max_trade_id = max(int(row["id"]) for row in rows)
            next_from_id = max_trade_id + 1
            if from_id is not None and next_from_id <= from_id:
                raise ValueError("Binance fill pagination did not advance")
            from_id = next_from_id
            if page_number == 19:
                raise ValueError("Binance fill history exceeded the 20-page reconciliation limit")
        raise ValueError("Binance fill history could not be fully paginated")
