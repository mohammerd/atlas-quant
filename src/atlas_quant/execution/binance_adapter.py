"""Binance Spot broker adapter for Atlas's guarded execution service.

This adapter exposes only Spot order submission, lookup, cancellation and fill
reconciliation. The application host must complete authorization and risk checks
before calling it, and must inject the exact account-bound credentials.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import re

from atlas_quant.compliance.policy import Side
from atlas_quant.execution.binance_readonly import BinanceSpotClient
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
    BrokerOrderReceipt,
    BrokerOrderStatus,
    ExecutionRequest,
)


_INSTRUMENT = re.compile(r"^[A-Z0-9]{2,20}/[A-Z0-9]{2,20}$")
_CLIENT_ORDER_ID = re.compile(r"^[A-Za-z0-9_-]{1,36}$")
_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")


def _symbol(instrument_id: str) -> str:
    """Normalize a canonical Atlas pair or a validated Binance symbol."""
    if not isinstance(instrument_id, str) or not instrument_id:
        raise ValueError("instrument_id must be a non-empty symbol")
    normalized = instrument_id.upper()
    if _INSTRUMENT.fullmatch(normalized):
        return normalized.replace("/", "")
    if re.fullmatch(r"[A-Z0-9]{4,32}", normalized):
        return normalized
    raise ValueError("instrument_id must be BASE/QUOTE or a compact Binance symbol")


def _canonical_instrument(instrument_id: str) -> str:
    """Require Atlas BASE/QUOTE notation when persisting a normalized fill."""
    if not isinstance(instrument_id, str) or not _INSTRUMENT.fullmatch(instrument_id.upper()):
        raise ValueError("fill instrument_id must use canonical BASE/QUOTE notation")
    return instrument_id.upper()


def _decimal(
    value: object,
    field: str,
    *,
    default: str | None = None,
    allow_zero: bool = True,
) -> Decimal:
    if value is None:
        if default is None:
            raise ValueError(f"Binance {field} is missing")
        value = default
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Binance {field} is not a valid decimal") from None
    if not result.is_finite() or result < 0 or (not allow_zero and result == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"Binance {field} must be finite and {qualifier}")
    return result


def _timestamp(payload: dict[str, object]) -> datetime:
    raw = payload.get("updateTime", payload.get("transactTime", payload.get("time")))
    if isinstance(raw, bool) or raw is None:
        raise ValueError("Binance order response omitted its event timestamp")
    try:
        millis = int(raw)
        return datetime.fromtimestamp(millis / 1000, tz=UTC)
    except (TypeError, ValueError, OSError, OverflowError):
        raise ValueError("Binance order response contained an invalid timestamp") from None


def _receipt(payload: dict[str, object], *, client_order_id: str) -> BrokerOrderReceipt:
    returned_client_id = payload.get("clientOrderId")
    if returned_client_id is not None and returned_client_id != client_order_id:
        raise ValueError("Binance returned a different client order ID")
    state = payload.get("status")
    if not isinstance(state, str) or not state:
        raise ValueError("Binance order response omitted its status")
    status_map = {
        "NEW": BrokerOrderStatus.OPEN,
        "PARTIALLY_FILLED": BrokerOrderStatus.PARTIALLY_FILLED,
        "FILLED": BrokerOrderStatus.FILLED,
        "CANCELED": BrokerOrderStatus.CANCELLED,
        "REJECTED": BrokerOrderStatus.REJECTED,
        "EXPIRED": BrokerOrderStatus.EXPIRED,
    }
    executed = _decimal(
        payload.get("executedQty"),
        "executed quantity",
        default="0",
        allow_zero=True,
    )
    average: Decimal | None = None
    if executed > 0:
        raw_average = payload.get("avgPrice")
        average = _decimal(raw_average, "average price") if raw_average is not None else Decimal("0")
        if average == 0:
            quote_total = _decimal(
                payload.get("cummulativeQuoteQty"),
                "cumulative quote quantity",
                default="0",
            )
            if quote_total > 0:
                average = quote_total / executed
            else:
                average = _decimal(payload.get("price"), "order price", allow_zero=False)
        if average <= 0:
            raise ValueError("Binance reported execution without a valid average price")
    venue_id = payload.get("orderId")
    return BrokerOrderReceipt(
        client_order_id=client_order_id,
        venue_order_id=str(venue_id) if venue_id is not None else None,
        status=status_map.get(state.upper(), BrokerOrderStatus.UNKNOWN),
        updated_at=_timestamp(payload),
        executed_quantity=executed,
        average_price=average,
    )


class BinanceSpotBrokerAdapter:
    """Adapter implementation bound to one verified Binance Spot credential."""

    def __init__(
        self,
        client: BinanceSpotClient,
        *,
        account_connection_id: str | None = None,
        account_credential_fingerprint: str | None = None,
    ) -> None:
        required_methods = (
            "place_spot_order",
            "fetch_order_by_client_id",
            "cancel_order_by_client_id",
            "fetch_my_trades",
        )
        if any(not callable(getattr(client, name, None)) for name in required_methods):
            raise TypeError("client does not implement the Binance Spot order interface")
        if account_connection_id is not None and not account_connection_id.strip():
            raise ValueError("account_connection_id must not be blank")
        if account_connection_id is None and account_credential_fingerprint is not None:
            raise ValueError("a credential fingerprint requires an account connection")
        if account_connection_id is not None and (
            not isinstance(account_credential_fingerprint, str)
            or not _FINGERPRINT.fullmatch(account_credential_fingerprint)
        ):
            raise ValueError("account-bound adapters require a lowercase SHA-256 credential fingerprint")
        self._client = client
        self.account_connection_id = account_connection_id
        self.account_credential_fingerprint = account_credential_fingerprint

    @staticmethod
    def _client_order_id(value: str) -> str:
        if not isinstance(value, str) or not _CLIENT_ORDER_ID.fullmatch(value):
            raise ValueError("client_order_id must contain 1-36 safe characters")
        return value

    def submit_order(
        self,
        request: ExecutionRequest,
        *,
        client_order_id: str,
    ) -> BrokerOrderReceipt:
        if not isinstance(request, ExecutionRequest):
            raise TypeError("request must be an ExecutionRequest")
        stable_id = self._client_order_id(client_order_id)
        intent = request.intent
        payload = self._client.place_spot_order(
            symbol=_symbol(intent.proposal.instrument_id),
            side=intent.proposal.side.value.upper(),
            order_type=request.order_type.value.upper(),
            quantity=str(intent.quantity),
            client_order_id=stable_id,
            price=str(request.limit_price) if request.limit_price is not None else None,
            time_in_force=request.time_in_force,
        )
        return _receipt(payload, client_order_id=stable_id)

    def fetch_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        stable_id = self._client_order_id(client_order_id)
        payload = self._client.fetch_order_by_client_id(
            symbol=_symbol(symbol),
            client_order_id=stable_id,
        )
        return _receipt(payload, client_order_id=stable_id)

    def cancel_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        stable_id = self._client_order_id(client_order_id)
        exchange_symbol = _symbol(symbol)
        acknowledgement = self._client.cancel_order_by_client_id(
            symbol=exchange_symbol,
            client_order_id=stable_id,
        )
        # A cancel acknowledgement is not final until Query Order confirms state.
        reconciled = self._client.fetch_order_by_client_id(
            symbol=exchange_symbol,
            client_order_id=stable_id,
        )
        return _receipt(reconciled or acknowledgement, client_order_id=stable_id)

    def fetch_fills(
        self,
        *,
        client_order_id: str,
        venue_order_id: str,
        symbol: str,
    ) -> tuple[BrokerFill, ...]:
        """Read every execution for one Binance order, preserving original-asset fees."""
        stable_id = self._client_order_id(client_order_id)
        try:
            numeric_order_id = int(venue_order_id)
        except (TypeError, ValueError):
            raise ValueError("Binance venue_order_id must be numeric") from None
        if numeric_order_id <= 0:
            raise ValueError("Binance venue_order_id must be positive")
        exchange_symbol = _symbol(symbol)
        canonical_instrument = _canonical_instrument(symbol)
        result: list[BrokerFill] = []
        seen_fill_ids: set[str] = set()
        from_id: int | None = None
        max_pages = 20
        for page_number in range(max_pages):
            rows = self._client.fetch_my_trades(
                exchange_symbol,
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
                    timestamp_ms = int(row["time"])
                except (KeyError, TypeError, ValueError):
                    raise ValueError("Binance returned an invalid fill identifier or timestamp") from None
                if trade_id < 0:
                    raise ValueError("Binance returned a negative trade ID")
                fill_id = str(trade_id)
                if fill_id in seen_fill_ids:
                    raise ValueError("Binance repeated a trade ID while paginating fills")
                if from_id is not None and trade_id < from_id:
                    raise ValueError("Binance returned a trade older than the requested page cursor")
                if not isinstance(row.get("isBuyer"), bool):
                    raise ValueError("Binance fill omitted its buyer/seller side")
                quantity = _decimal(row.get("qty"), "fill quantity", allow_zero=False)
                price = _decimal(row.get("price"), "fill price", allow_zero=False)
                fee_amount = _decimal(
                    row.get("commission"),
                    "commission",
                    default="0",
                    allow_zero=True,
                )
                fees: tuple[BrokerFee, ...] = ()
                if fee_amount != 0:
                    fee_asset = row.get("commissionAsset")
                    if not isinstance(fee_asset, str) or not fee_asset.isalnum():
                        raise ValueError("Binance fee amount omitted its fee asset")
                    fees = (BrokerFee(currency=fee_asset.upper(), amount=fee_amount),)
                try:
                    executed_at = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
                except (ValueError, OverflowError, OSError):
                    raise ValueError("Binance fill contained an invalid execution timestamp") from None
                result.append(BrokerFill(
                    provider="binance_spot",
                    provider_fill_id=fill_id,
                    venue_order_id=str(numeric_order_id),
                    client_order_id=stable_id,
                    instrument_id=canonical_instrument,
                    side=Side.BUY if row["isBuyer"] else Side.SELL,
                    quantity=quantity,
                    price=price,
                    fees=fees,
                    executed_at=executed_at,
                ))
                seen_fill_ids.add(fill_id)
            if len(rows) < 1000:
                return tuple(result)
            max_trade_id = max(int(row["id"]) for row in rows)
            next_from_id = max_trade_id + 1
            if from_id is not None and next_from_id <= from_id:
                raise ValueError("Binance fill pagination did not advance")
            from_id = next_from_id
            if page_number == max_pages - 1:
                raise ValueError("Binance fill history exceeded the reconciliation page limit")
        raise ValueError("Binance fill history could not be fully paginated")

