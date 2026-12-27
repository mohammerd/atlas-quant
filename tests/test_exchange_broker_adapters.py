from datetime import UTC, datetime
from decimal import Decimal

from atlas_quant.execution.binance_adapter import BinanceSpotBrokerAdapter
from atlas_quant.execution.bitget_adapter import BitgetUTASpotBrokerAdapter
from atlas_quant.execution.contracts import (
    BrokerOrderStatus,
    ExecutionRequest,
    OrderType,
)
from atlas_quant.execution.bitget_readonly import BitgetUTAClient
from atlas_quant.execution.binance_readonly import BinanceSpotClient
from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import OrderIntent


NOW = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)


def make_request(order_type=OrderType.MARKET):
    intent = OrderIntent(
        intent_id="intent-adapter",
        proposal=TradeProposal(
            instrument_id="BTC/USDT",
            asset_class=AssetClass.CRYPTO,
            side=Side.BUY,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
            possession_confirmed=True,
        ),
        quantity=Decimal("0.01"),
        quote_currency="USDT",
        strategy_id="unit-test",
        strategy_version="1.0",
        proposed_at=NOW,
        reference_price=Decimal("60000"),
    )
    return ExecutionRequest(
        intent,
        order_type=order_type,
        limit_price=Decimal("59900") if order_type is OrderType.LIMIT else None,
    )


class FakeBinanceClient:
    def __init__(self):
        self.calls = []

    def place_spot_order(self, **kwargs):
        self.calls.append(("place", kwargs))
        return {
            "symbol": "BTCUSDT",
            "orderId": 123,
            "clientOrderId": kwargs["client_order_id"],
            "status": "NEW",
            "executedQty": "0",
            "updateTime": 1_800_000_000_000,
        }

    def fetch_order_by_client_id(self, **kwargs):
        self.calls.append(("query", kwargs))
        return {
            "symbol": "BTCUSDT",
            "orderId": 123,
            "clientOrderId": kwargs["client_order_id"],
            "status": "FILLED",
            "executedQty": "0.01",
            "cummulativeQuoteQty": "600",
            "updateTime": 1_800_000_000_100,
        }

    def cancel_order_by_client_id(self, **kwargs):
        self.calls.append(("cancel", kwargs))
        return {
            "symbol": "BTCUSDT",
            "orderId": 123,
            "clientOrderId": kwargs["client_order_id"],
            "status": "CANCELED",
            "executedQty": "0",
            "updateTime": 1_800_000_000_100,
        }


class FakeBitgetClient:
    def __init__(self):
        self.calls = []

    def place_spot_order(self, **kwargs):
        self.calls.append(("place", kwargs))
        return {
            "code": "00000",
            "data": {"orderId": "123456789", "clientOid": kwargs["client_order_id"]},
        }

    def fetch_order_by_client_id(self, **kwargs):
        self.calls.append(("query", kwargs))
        return {
            "code": "00000",
            "data": {
                "orderId": "123456789",
                "clientOid": kwargs["client_order_id"],
                "orderStatus": "filled",
                "cumExecQty": "0.01",
                "avgPrice": "60000",
                "updatedTime": "1800000000100",
            },
        }

    def cancel_order_by_client_id(self, **kwargs):
        self.calls.append(("cancel", kwargs))
        return {
            "code": "00000",
            "data": {"orderId": "123456789", "clientOid": kwargs["client_order_id"]},
        }


def test_binance_adapter_maps_market_order_and_fill_reconciliation():
    client = FakeBinanceClient()
    adapter = BinanceSpotBrokerAdapter(client)  # type: ignore[arg-type]
    request = make_request()
    client_id = "aq-0123456789abcdef0123456789"

    submitted = adapter.submit_order(request, client_order_id=client_id)
    assert submitted.client_order_id == client_id
    assert submitted.venue_order_id == "123"
    assert submitted.status is BrokerOrderStatus.OPEN
    assert client.calls[0][1]["symbol"] == "BTCUSDT"
    assert client.calls[0][1]["side"] == "BUY"

    reconciled = adapter.fetch_order(client_order_id=client_id, symbol="BTC/USDT")
    assert reconciled.status is BrokerOrderStatus.FILLED
    assert reconciled.executed_quantity == Decimal("0.01")
    assert reconciled.average_price == Decimal("60000")


def test_binance_adapter_cancel_confirms_final_order_state():
    client = FakeBinanceClient()
    adapter = BinanceSpotBrokerAdapter(client)  # type: ignore[arg-type]
    receipt = adapter.cancel_order(client_order_id="aq-0123456789abcdef0123456789", symbol="BTCUSDT")
    assert receipt.status is BrokerOrderStatus.FILLED
    assert [call[0] for call in client.calls] == ["cancel", "query"]


def test_bitget_adapter_maps_ack_then_queries_real_order_status():
    client = FakeBitgetClient()
    adapter = BitgetUTASpotBrokerAdapter(client)  # type: ignore[arg-type]
    client_id = "aq-0123456789abcdef0123456789"

    receipt = adapter.submit_order(make_request(), client_order_id=client_id)
    assert receipt.client_order_id == client_id
    assert receipt.venue_order_id == "123456789"
    assert receipt.status is BrokerOrderStatus.FILLED
    assert receipt.executed_quantity == Decimal("0.01")
    assert receipt.average_price == Decimal("60000")
    assert [call[0] for call in client.calls] == ["place", "query"]


def test_bitget_adapter_cancellation_queries_final_state():
    client = FakeBitgetClient()
    adapter = BitgetUTASpotBrokerAdapter(client)  # type: ignore[arg-type]
    receipt = adapter.cancel_order(client_order_id="aq-0123456789abcdef0123456789", symbol="BTCUSDT")
    assert receipt.status is BrokerOrderStatus.FILLED
    assert [call[0] for call in client.calls] == ["cancel", "query"]


def test_broker_adapters_keep_order_writes_inside_spot_contract():
    assert hasattr(BinanceSpotClient, "place_spot_order")
    assert hasattr(BitgetUTAClient, "place_spot_order")
    assert not hasattr(BinanceSpotClient, "withdraw")
    assert not hasattr(BitgetUTAClient, "withdraw")
    assert not hasattr(BinanceSpotClient, "transfer")
    assert not hasattr(BitgetUTAClient, "transfer")
