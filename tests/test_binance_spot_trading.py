import json
from urllib.parse import parse_qs, urlparse
from urllib.request import Request

import pytest

from datetime import UTC, datetime
from decimal import Decimal

from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind
from atlas_quant.execution.binance_adapter import BinanceSpotBrokerAdapter
from atlas_quant.execution.contracts import BrokerOrderStatus, ExecutionRequest, OrderType
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import OrderIntent

from atlas_quant.execution.binance_readonly import BinanceReadOnlyError, BinanceSpotClient



def test_binance_spot_trading_permission_requires_trading_and_hmac_ip_restriction():
    permissions = {
        "enableReading": True,
        "enableSpotAndMarginTrading": True,
        "enableWithdrawals": False,
        "enableInternalTransfer": False,
        "permitsUniversalTransfer": False,
        "enableMargin": False,
        "enableFutures": False,
        "enableVanillaOptions": False,
        "enablePortfolioMarginTrading": False,
        "enableFixApiTrade": False,
        "ipRestrict": True,
    }
    client = BinanceSpotClient(
        "key",
        "secret",
        transport=lambda request, timeout: json.dumps(permissions).encode(),
    )
    report = client.verify_spot_trading_permissions()
    assert report["spot_trading"] is True
    assert report["signature_type"] == "hmac"
    assert report["ip_restricted"] is True
    assert report["withdrawals"] is False

    unsafe = dict(permissions, enableWithdrawals=True)
    client = BinanceSpotClient(
        "key", "secret",
        transport=lambda request, timeout: json.dumps(unsafe).encode(),
    )
    with pytest.raises(BinanceReadOnlyError, match="unsupported permissions"):
        client.verify_spot_trading_permissions()


def test_binance_ed25519_signing_supports_trade_permission_without_ip_restriction():
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_key = private_key.public_key()
    permission_payload = {
        "enableReading": True,
        "enableSpotAndMarginTrading": True,
        "enableWithdrawals": False,
        "enableInternalTransfer": False,
        "permitsUniversalTransfer": False,
        "enableMargin": False,
        "enableFutures": False,
        "enableVanillaOptions": False,
        "enablePortfolioMarginTrading": False,
        "enableFixApiTrade": False,
        "ipRestrict": False,
    }
    signatures = []

    def transport(request: Request, timeout: float) -> bytes:
        query = parse_qs(urlparse(request.full_url).query)
        signature = base64.b64decode(query["signature"][0])
        unsigned = request.full_url.split("?", 1)[1].rsplit("&signature=", 1)[0]
        public_key.verify(signature, unsigned.encode())
        signatures.append(request.method)
        return json.dumps(permission_payload).encode()

    client = BinanceSpotClient(
        "ed25519-public-key",
        private_pem,
        key_type="ed25519",
        transport=transport,
        clock_ms=lambda: 1_777_000_000_000,
    )
    report = client.verify_spot_trading_permissions()
    assert report["signature_type"] == "ed25519"
    assert report["spot_trading"] is True
    assert report["ip_restricted"] is False
    assert signatures == ["GET"]
    assert "BEGIN PRIVATE KEY" not in repr(client)
    assert not hasattr(client, "withdraw")


TESTNET_NOW_MS = 1_777_000_000_000
ATLAS_CLIENT_ORDER_ID = "aq-0123456789abcdef0123456789ab"


def test_binance_spot_testnet_uses_isolated_rest_host_and_rejects_sapi():
    calls = []

    def transport(request: Request, timeout: float) -> bytes:
        calls.append(request.full_url)
        if urlparse(request.full_url).path.endswith("/time"):
            return b'{"serverTime":1777000000100}'
        return b'{"balances":[]}'

    client = BinanceSpotClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        clock_ms=lambda: TESTNET_NOW_MS,
        transport=transport,
    )
    client.sync_server_time()
    client.fetch_account()

    assert calls[0].startswith("https://testnet.binance.vision/api/")
    assert calls[1].startswith("https://testnet.binance.vision/api/")
    assert all("api.binance.com" not in url for url in calls)
    with pytest.raises(ValueError, match="does not support SAPI"):
        client.fetch_api_restrictions()


def test_binance_default_environment_remains_production():
    seen = []

    client = BinanceSpotClient(
        "key",
        "secret",
        transport=lambda request, timeout: (seen.append(request.full_url) or b'{"serverTime":1777000000100}'),
    )
    client.sync_server_time()
    assert seen[0].startswith("https://api.binance.com/api/")


class FakeBinanceExecutionClient:
    def __init__(self):
        self.calls = []
        self.order = {
            "orderId": 123456,
            "clientOrderId": ATLAS_CLIENT_ORDER_ID,
            "status": "NEW",
            "executedQty": "0",
            "cummulativeQuoteQty": "0",
            "updateTime": TESTNET_NOW_MS,
        }
        self.trade_pages = []

    def place_spot_order(self, **kwargs):
        self.calls.append(("place", kwargs))
        return self.order

    def fetch_order_by_client_id(self, **kwargs):
        self.calls.append(("query", kwargs))
        return self.order

    def cancel_order_by_client_id(self, **kwargs):
        self.calls.append(("cancel", kwargs))
        return {"clientOrderId": kwargs["client_order_id"], "status": "CANCELED", "orderId": 123456, "executedQty": "0", "updateTime": TESTNET_NOW_MS}

    def fetch_my_trades(self, symbol, **kwargs):
        self.calls.append(("fills", {"symbol": symbol, **kwargs}))
        if self.trade_pages:
            return self.trade_pages.pop(0)
        return []


def _binance_execution_request(*, side=Side.BUY, owned=False):
    intent = OrderIntent(
        intent_id="intent-spot-001",
        proposal=TradeProposal(
            instrument_id="BTC/USDT",
            asset_class=AssetClass.CRYPTO,
            side=side,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
            ownership_confirmed=owned,
            possession_confirmed=owned,
        ),
        quantity=Decimal("0.001"),
        quote_currency="USDT",
        strategy_id="test-strategy",
        strategy_version="1",
        proposed_at=datetime.fromtimestamp(TESTNET_NOW_MS / 1000, tz=UTC),
        reference_price=Decimal("65000"),
    )
    return ExecutionRequest(
        intent=intent,
        order_type=OrderType.LIMIT,
        limit_price=Decimal("65000"),
        time_in_force="GTC",
    )


def test_binance_broker_adapter_maps_order_and_normalizes_receipt():
    client = FakeBinanceExecutionClient()
    adapter = BinanceSpotBrokerAdapter(client)

    receipt = adapter.submit_order(
        _binance_execution_request(),
        client_order_id=ATLAS_CLIENT_ORDER_ID,
    )

    assert client.calls[0] == (
        "place",
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "order_type": "LIMIT",
            "quantity": "0.001",
            "client_order_id": ATLAS_CLIENT_ORDER_ID,
            "price": "65000",
            "time_in_force": "GTC",
        },
    )
    assert receipt.status is BrokerOrderStatus.OPEN
    assert receipt.venue_order_id == "123456"
    assert receipt.executed_quantity == Decimal("0")
    assert receipt.average_price is None


def test_binance_broker_adapter_reconciles_partial_fills_and_original_fee_asset():
    client = FakeBinanceExecutionClient()
    client.order = {
        **client.order,
        "status": "PARTIALLY_FILLED",
        "executedQty": "0.0004",
        "cummulativeQuoteQty": "26",
    }
    client.trade_pages = [[{
        "id": 7001,
        "orderId": 123456,
        "isBuyer": True,
        "qty": "0.0004",
        "price": "65000",
        "commission": "0.0000004",
        "commissionAsset": "BTC",
        "time": TESTNET_NOW_MS,
    }]]
    adapter = BinanceSpotBrokerAdapter(client)

    order = adapter.fetch_order(client_order_id=ATLAS_CLIENT_ORDER_ID, symbol="BTC/USDT")
    fills = adapter.fetch_fills(
        client_order_id=ATLAS_CLIENT_ORDER_ID,
        venue_order_id="123456",
        symbol="BTC/USDT",
    )

    assert order.status is BrokerOrderStatus.PARTIALLY_FILLED
    assert order.average_price == Decimal("65000")
    assert len(fills) == 1
    assert fills[0].provider_fill_id == "7001"
    assert fills[0].instrument_id == "BTC/USDT"
    assert fills[0].side is Side.BUY
    assert fills[0].fees[0].currency == "BTC"
    assert fills[0].fees[0].amount == Decimal("0.0000004")


def test_binance_broker_adapter_rejects_mismatched_client_ids_and_malformed_symbols():
    client = FakeBinanceExecutionClient()
    adapter = BinanceSpotBrokerAdapter(client)

    client.order = {**client.order, "clientOrderId": "another-order"}
    with pytest.raises(ValueError, match="different client order ID"):
        adapter.fetch_order(client_order_id=ATLAS_CLIENT_ORDER_ID, symbol="BTC/USDT")

    with pytest.raises(ValueError, match="BASE/QUOTE"):
        adapter.fetch_order(client_order_id=ATLAS_CLIENT_ORDER_ID, symbol="BTC-USDT")


def test_binance_broker_adapter_binds_connected_account_to_credential_fingerprint():
    client = FakeBinanceExecutionClient()
    with pytest.raises(ValueError, match="credential fingerprint"):
        BinanceSpotBrokerAdapter(client, account_connection_id="connection-1")

    adapter = BinanceSpotBrokerAdapter(
        client,
        account_connection_id="connection-1",
        account_credential_fingerprint="a" * 64,
    )
    assert adapter.account_connection_id == "connection-1"
    assert adapter.account_credential_fingerprint == "a" * 64
