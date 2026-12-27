from datetime import UTC, datetime
from decimal import Decimal

import pytest

from atlas_quant.execution.binance_adapter import BinanceSpotBrokerAdapter
from atlas_quant.execution.bitget_adapter import BitgetUTASpotBrokerAdapter
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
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

    def fetch_my_trades(self, symbol, *, limit=100, order_id=None, from_id=None):
        self.calls.append(("trades", {
            "symbol": symbol, "limit": limit, "order_id": order_id, "from_id": from_id
        }))
        return [
            {
                "id": 456,
                "orderId": 123,
                "price": "60000",
                "qty": "0.004",
                "commission": "0.00001",
                "commissionAsset": "BNB",
                "time": 1_800_000_000_200,
                "isBuyer": True,
            },
            {
                "id": 457,
                "orderId": 123,
                "price": "60010",
                "qty": "0.006",
                "commission": "0.00002",
                "commissionAsset": "BNB",
                "time": 1_800_000_000_300,
                "isBuyer": True,
            },
        ]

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

    def fetch_fills(self, **kwargs):
        self.calls.append(("fills", kwargs))
        page = sum(1 for call in self.calls if call[0] == "fills")
        if page == 1:
            rows = [{
                "category": "SPOT",
                "orderId": "123456789",
                "clientOid": "aq-0123456789abcdef0123456789",
                "execId": "bg-fill-1",
                "execPrice": "60000",
                "execQty": "0.004",
                "side": "buy",
                "feeDetail": [{"feeCoin": "USDT", "fee": "0.04"}],
                "createdTime": "1800000000200",
            }]
            cursor = "page-two"
        else:
            rows = [{
                "category": "SPOT",
                "orderId": "123456789",
                "clientOid": "aq-0123456789abcdef0123456789",
                "execId": "bg-fill-2",
                "execPrice": "60010",
                "execQty": "0.006",
                "side": "buy",
                "feeDetail": [{"feeCoin": "BNB", "fee": "0.00002"}],
                "createdTime": "1800000000300",
            }]
            cursor = ""
        return {"code": "00000", "data": {"list": rows, "cursor": cursor}}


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



def test_binance_adapter_reads_order_scoped_fills_and_preserves_commission_asset():
    client = FakeBinanceClient()
    adapter = BinanceSpotBrokerAdapter(client)  # type: ignore[arg-type]
    client_id = "aq-0123456789abcdef0123456789"

    fills = adapter.fetch_fills(
        client_order_id=client_id,
        venue_order_id="123",
        symbol="BTC/USDT",
    )
    assert len(fills) == 2
    assert fills[0].provider == "binance_spot"
    assert fills[0].provider_fill_id == "456"
    assert fills[0].quantity == Decimal("0.004")
    assert fills[0].price == Decimal("60000")
    assert fills[0].fees == (BrokerFee(currency="BNB", amount=Decimal("0.00001")),)
    assert fills[1].provider_fill_id == "457"
    assert client.calls[-1] == (
        "trades",
        {"symbol": "BTCUSDT", "limit": 1000, "order_id": 123, "from_id": None},
    )



def test_binance_adapter_paginates_more_than_1000_trades_for_one_order():
    class PagedBinanceClient(FakeBinanceClient):
        def fetch_my_trades(self, symbol, *, limit=100, order_id=None, from_id=None):
            self.calls.append(("trades", {
                "symbol": symbol, "limit": limit, "order_id": order_id, "from_id": from_id
            }))
            start = from_id if from_id is not None else 1000
            count = 1 if from_id is not None else 1000
            return [{
                "id": trade_id,
                "orderId": order_id,
                "price": "60000",
                "qty": "0.000001",
                "commission": "0",
                "time": 1_800_000_000_200,
                "isBuyer": True,
            } for trade_id in range(start, start + count)]

    client = PagedBinanceClient()
    adapter = BinanceSpotBrokerAdapter(client)  # type: ignore[arg-type]
    fills = adapter.fetch_fills(
        client_order_id="aq-0123456789abcdef0123456789",
        venue_order_id="123",
        symbol="BTC/USDT",
    )
    assert len(fills) == 1001
    assert fills[0].provider_fill_id == "1000"
    assert fills[-1].provider_fill_id == "2000"
    assert [call[1]["from_id"] for call in client.calls if call[0] == "trades"] == [None, 2000]


def test_broker_fee_accepts_negative_exchange_rebate():
    rebate = BrokerFee(currency="USDT", amount=Decimal("-0.01"))
    assert rebate.to_payload() == {"currency": "USDT", "amount": "-0.01"}


def test_bitget_adapter_consumes_all_cursor_pages_and_preserves_each_fee_coin():
    client = FakeBitgetClient()
    adapter = BitgetUTASpotBrokerAdapter(client)  # type: ignore[arg-type]
    client_id = "aq-0123456789abcdef0123456789"

    fills = adapter.fetch_fills(
        client_order_id=client_id,
        venue_order_id="123456789",
        symbol="BTC/USDT",
    )
    assert len(fills) == 2
    assert [fill.provider_fill_id for fill in fills] == ["bg-fill-1", "bg-fill-2"]
    assert fills[0].fees == (BrokerFee(currency="USDT", amount=Decimal("0.04")),)
    assert fills[1].fees == (BrokerFee(currency="BNB", amount=Decimal("0.00002")),)
    assert [call[1]["cursor"] for call in client.calls if call[0] == "fills"] == [None, "page-two"]


def test_broker_fill_rejects_invalid_quantity_and_currency():
    from atlas_quant.compliance.policy import Side

    with pytest.raises(ValueError, match="fill quantity"):
        BrokerFill(
            provider="binance_spot",
            provider_fill_id="fill-1",
            venue_order_id="venue-1",
            client_order_id="client-1",
            instrument_id="BTC/USDT",
            side=Side.BUY,
            quantity=Decimal("0"),
            price=Decimal("100"),
            fees=(),
            executed_at=NOW,
        )
    with pytest.raises(ValueError, match="fee currency"):
        BrokerFee(currency="usdt", amount=Decimal("0.01"))
