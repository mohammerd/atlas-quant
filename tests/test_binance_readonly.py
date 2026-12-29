import hashlib
import hmac
import json
from urllib.parse import parse_qs, urlparse
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from atlas_quant.execution.binance_readonly import (
    BinanceReadOnlyError,
    BinanceSpotReadOnlyClient,
)


def test_binance_account_uses_signed_user_data_get_request():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        params = parse_qs(parsed.query)
        signature = params.pop("signature")[0]
        unsigned_query = request.full_url.split("?", 1)[1].rsplit("&signature=", 1)[0]
        expected = hmac.new(b"private-secret", unsigned_query.encode(), hashlib.sha256).hexdigest()
        seen.update({
            "method": request.method,
            "path": parsed.path,
            "key": {key.casefold(): value for key, value in request.header_items()}["x-mbx-apikey"],
            "signature_valid": hmac.compare_digest(signature, expected),
            "timestamp": params["timestamp"][0],
            "recv_window": params["recvWindow"][0],
            "timeout": timeout,
        })
        return json.dumps({"balances": [{"asset": "USDT", "free": "12.3"}]}).encode()

    client = BinanceSpotReadOnlyClient(
        "public-key",
        "private-secret",
        clock_ms=lambda: 1_777_000_000_000,
        transport=transport,
    )
    account = client.fetch_account()

    assert account["balances"][0]["asset"] == "USDT"
    assert seen == {
        "method": "GET",
        "path": "/api/v3/account",
        "key": "public-key",
        "signature_valid": True,
        "timestamp": "1777000000000",
        "recv_window": "5000",
        "timeout": 15.0,
    }
    assert "public-key" not in repr(client)
    assert "private-secret" not in repr(client)
    assert not hasattr(client, "create_order")
    assert not hasattr(client, "submit_order")
    assert not hasattr(client, "withdraw")


def test_binance_server_time_sync_adjusts_signed_request_timestamp():
    seen = []

    def transport(request: Request, timeout: float) -> bytes:
        path = urlparse(request.full_url).path
        if path.endswith("/time"):
            return b'{"serverTime":1777000000100}'
        seen.append(parse_qs(urlparse(request.full_url).query)["timestamp"][0])
        return b'{"balances":[]}'

    client = BinanceSpotReadOnlyClient(
        "key", "secret", clock_ms=lambda: 1_777_000_000_000, transport=transport
    )
    client.sync_server_time()
    client.fetch_account()
    assert seen == ["1777000000100"]


def test_binance_open_orders_and_my_trades_are_get_only_and_validate_symbols():
    calls = []

    def transport(request: Request, timeout: float) -> bytes:
        calls.append(request)
        if urlparse(request.full_url).path.endswith("/openOrders"):
            return b'[{"symbol":"BTCUSDT","status":"NEW"}]'
        return b'[{"symbol":"BTCUSDT","qty":"0.1"}]'

    client = BinanceSpotReadOnlyClient("key", "secret", transport=transport)
    assert client.fetch_open_orders("btcusdt")[0]["status"] == "NEW"
    assert client.fetch_my_trades("BTCUSDT", limit=10)[0]["qty"] == "0.1"
    assert all(request.method == "GET" for request in calls)
    with pytest.raises(ValueError, match="symbol"):
        client.fetch_open_orders("../BTCUSDT")


def test_binance_read_only_client_sanitizes_http_and_api_errors():
    def http_failure(request: Request, timeout: float) -> bytes:
        raise HTTPError(request.full_url, 401, "unauthorized", {}, None)

    client = BinanceSpotReadOnlyClient("key", "private-secret", transport=http_failure)
    with pytest.raises(BinanceReadOnlyError, match="HTTP status 401") as exc:
        client.fetch_account()
    assert "private-secret" not in str(exc.value)

    client = BinanceSpotReadOnlyClient(
        "key", "secret", transport=lambda request, timeout: b'{"code":-1022,"msg":"invalid"}'
    )
    with pytest.raises(BinanceReadOnlyError, match="error code -1022"):
        client.fetch_account()


def test_binance_read_only_client_validates_credentials_timeout_and_trade_limit():
    with pytest.raises(ValueError, match="API key"):
        BinanceSpotReadOnlyClient("", "secret")
    with pytest.raises(ValueError, match="API secret"):
        BinanceSpotReadOnlyClient("key", "")
    with pytest.raises(ValueError, match="positive"):
        BinanceSpotReadOnlyClient("key", "secret", timeout=0)
    client = BinanceSpotReadOnlyClient("key", "secret", transport=lambda request, timeout: b"[]")
    with pytest.raises(ValueError, match="limit"):
        client.fetch_my_trades("BTCUSDT", limit=1001)

def test_binance_api_restrictions_fail_closed_for_trade_transfer_or_withdrawal():
    base = {
        "enableReading": True,
        "enableWithdrawals": False,
        "enableInternalTransfer": False,
        "permitsUniversalTransfer": False,
        "enableMargin": False,
        "enableFutures": False,
        "enableVanillaOptions": False,
        "enableSpotAndMarginTrading": False,
        "enablePortfolioMarginTrading": False,
        "enableFixApiTrade": False,
        "ipRestrict": True,
    }

    def transport(request: Request, timeout: float) -> bytes:
        assert urlparse(request.full_url).path == "/sapi/v1/account/apiRestrictions"
        return json.dumps(base).encode()

    client = BinanceSpotReadOnlyClient("key", "secret", transport=transport)
    assert client.verify_read_only_permissions() == {
        "reading": True,
        "ip_restricted": True,
        "withdrawals": False,
        "transfers": False,
        "trading": False,
    }

    for unsafe_field in ("enableWithdrawals", "enableInternalTransfer", "enableSpotAndMarginTrading"):
        unsafe = dict(base)
        unsafe[unsafe_field] = True
        client = BinanceSpotReadOnlyClient(
            "key", "secret", transport=lambda request, timeout, payload=unsafe: json.dumps(payload).encode()
        )
        with pytest.raises(BinanceReadOnlyError, match="non-read permissions"):
            client.verify_read_only_permissions()


def test_binance_testnet_access_uses_signed_spot_account_endpoint_only():
    requests = []

    def transport(request: Request, timeout: float) -> bytes:
        requests.append(request)
        assert urlparse(request.full_url).netloc == "testnet.binance.vision"
        assert urlparse(request.full_url).path == "/api/v3/account"
        return json.dumps({
            "accountType": "SPOT",
            "canTrade": True,
            "permissions": ["SPOT"],
            "balances": [],
        }).encode()

    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
        clock_ms=lambda: 1_777_000_000_000,
    )
    report = client.verify_spot_testnet_access()

    assert client.environment == "testnet"
    assert report["reading"] is True
    assert report["spot_trading"] is False
    assert report["account_spot_trading_enabled"] is True
    assert report["spot_trading_verified"] is False
    assert report["key_trade_permission_verified"] is False
    assert report["verification_method"] == "signed_spot_account_canTrade"
    assert report["signature_type"] == "hmac"
    assert report["withdrawals"] is False
    assert report["transfers"] is False
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert "signature=" in requests[0].full_url


def test_binance_testnet_access_rejects_account_without_spot_trading():
    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: b'{"accountType":"SPOT","canTrade":false,"permissions":[],"balances":[]}',
    )
    with pytest.raises(BinanceReadOnlyError, match="Spot trading enabled"):
        client.verify_spot_testnet_access()


def test_binance_testnet_access_check_cannot_be_used_for_production():
    client = BinanceSpotReadOnlyClient(
        "production-key",
        "production-secret",
        transport=lambda request, timeout: b'{"accountType":"SPOT","canTrade":true,"permissions":["SPOT"],"balances":[]}',
    )
    with pytest.raises(ValueError, match="environment='testnet'"):
        client.verify_spot_testnet_access()


def test_binance_testnet_order_permission_uses_signed_non_executing_order_test_endpoint():
    requests = []

    def transport(request: Request, timeout: float) -> bytes:
        requests.append(request)
        parsed = urlparse(request.full_url)
        assert parsed.netloc == "testnet.binance.vision"
        assert parsed.path == "/api/v3/order/test"
        assert request.method == "POST"
        params = parse_qs(parsed.query)
        assert params["symbol"] == ["BTCUSDT"]
        assert params["side"] == ["BUY"]
        assert params["type"] == ["MARKET"]
        assert params["quoteOrderQty"] == ["10"]
        signature = params.pop("signature")[0]
        unsigned_query = request.full_url.split("?", 1)[1].rsplit("&signature=", 1)[0]
        expected = hmac.new(b"testnet-secret", unsigned_query.encode(), hashlib.sha256).hexdigest()
        assert hmac.compare_digest(signature, expected)
        headers = {key.casefold(): value for key, value in request.header_items()}
        assert headers["x-mbx-apikey"] == "testnet-key"
        return b"{}"

    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
        clock_ms=lambda: 1_777_000_000_000,
    )
    result = client.test_spot_order_permission(symbol="BTCUSDT", quote_order_qty="10")

    assert result == {
        "validated": True,
        "matching_engine_submission": False,
        "symbol": "BTCUSDT",
        "quote_order_qty": "10",
    }
    assert len(requests) == 1


def test_binance_order_test_endpoint_is_unavailable_in_production():
    client = BinanceSpotReadOnlyClient(
        "production-key",
        "production-secret",
        transport=lambda request, timeout: b"{}",
    )
    with pytest.raises(ValueError, match="environment='testnet'"):
        client.test_spot_order_permission()


def test_binance_testnet_order_permission_rejects_invalid_quote_amount():
    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: b"{}",
    )
    for amount in ("0", "-1", "NaN", "Infinity", "not-a-number"):
        with pytest.raises(ValueError, match="positive decimal"):
            client.test_spot_order_permission(quote_order_qty=amount)


def test_binance_all_orders_uses_signed_bounded_spot_get_request():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        params = parse_qs(parsed.query)
        signature = params.pop("signature")[0]
        unsigned_query = request.full_url.split("?", 1)[1].rsplit("&signature=", 1)[0]
        expected = hmac.new(b"private-secret", unsigned_query.encode(), hashlib.sha256).hexdigest()
        headers = {key.casefold(): value for key, value in request.header_items()}
        seen.update({
            "method": request.method,
            "path": parsed.path,
            "symbol": params["symbol"][0],
            "start_time": params["startTime"][0],
            "end_time": params["endTime"][0],
            "limit": params["limit"][0],
            "signature_valid": hmac.compare_digest(signature, expected),
            "api_key": headers["x-mbx-apikey"],
            "timeout": timeout,
        })
        return b'[{"symbol":"BTCUSDT","orderId":1001,"time":1777000000000}]'

    client = BinanceSpotReadOnlyClient(
        "public-key",
        "private-secret",
        clock_ms=lambda: 1_777_000_000_000,
        transport=transport,
    )
    rows = client.fetch_all_orders(
        "btcusdt", start_time_ms=1_777_000_000_000, end_time_ms=1_777_000_000_500, limit=25
    )

    assert rows[0]["orderId"] == 1001
    assert seen == {
        "method": "GET",
        "path": "/api/v3/allOrders",
        "symbol": "BTCUSDT",
        "start_time": "1777000000000",
        "end_time": "1777000000500",
        "limit": "25",
        "signature_valid": True,
        "api_key": "public-key",
        "timeout": 15.0,
    }


def test_binance_my_trades_supports_time_bounded_reads_without_cursor_mix():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        params = parse_qs(parsed.query)
        seen.update({"path": parsed.path, "params": params, "method": request.method})
        return b'[{"symbol":"BTCUSDT","id":7,"orderId":9,"time":1777000000000}]'

    client = BinanceSpotReadOnlyClient(
        "public-key",
        "private-secret",
        clock_ms=lambda: 1_777_000_000_000,
        transport=transport,
    )
    rows = client.fetch_my_trades(
        "BTCUSDT", start_time_ms=1_777_000_000_000, end_time_ms=1_777_000_000_500, limit=10
    )

    assert rows[0]["id"] == 7
    assert seen["path"] == "/api/v3/myTrades"
    assert seen["method"] == "GET"
    assert seen["params"]["startTime"] == ["1777000000000"]
    assert seen["params"]["endTime"] == ["1777000000500"]
    with pytest.raises(ValueError, match="cannot be combined"):
        client.fetch_my_trades(
            "BTCUSDT",
            from_id=1,
            start_time_ms=1_777_000_000_000,
            end_time_ms=1_777_000_000_500,
        )



def test_binance_fetch_spot_symbol_universe_returns_every_tradable_pair():
    requests = []
    payload = {
        "symbols": [
            {
                "symbol": "BTCUSDT",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "status": "TRADING",
                "isSpotTradingAllowed": True,
            },
            {
                "symbol": "BTCBNB",
                "baseAsset": "BTC",
                "quoteAsset": "BNB",
                "status": "TRADING",
                "isSpotTradingAllowed": True,
            },
            {
                "symbol": "ETHBTC",
                "baseAsset": "ETH",
                "quoteAsset": "BTC",
                "status": "BREAK",
                "isSpotTradingAllowed": True,
            },
            {
                "symbol": "LTCUSDT",
                "baseAsset": "LTC",
                "quoteAsset": "USDT",
                "status": "BREAK",
                "isSpotTradingAllowed": False,
            },
        ]
    }

    def transport(request: Request, timeout: float) -> bytes:
        requests.append(request)
        assert request.method == "GET"
        assert urlparse(request.full_url).netloc == "testnet.binance.vision"
        assert urlparse(request.full_url).path == "/api/v3/exchangeInfo"
        assert "x-mbx-apikey" not in {
            key.casefold() for key, _ in request.header_items()
        }
        return json.dumps(payload).encode()

    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
    )

    assert client.fetch_spot_symbol_universe() == {
        "BTCBNB": ("BTC", "BNB"),
        "BTCUSDT": ("BTC", "USDT"),
        "ETHBTC": ("ETH", "BTC"),
    }
    assert len(requests) == 1


@pytest.mark.parametrize(
    "symbols",
    [
        [{"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING"}],
        [{
            "symbol": "BTCUSDT",
            "baseAsset": "BTC",
            "quoteAsset": "USDT",
            "status": "TRADING",
            "isSpotTradingAllowed": True,
        }, {
            "symbol": "BTCUSDT",
            "baseAsset": "BTC",
            "quoteAsset": "USDT",
            "status": "TRADING",
            "isSpotTradingAllowed": True,
        }],
        [{
            "symbol": "BTCUSDT",
            "baseAsset": "BTC",
            "quoteAsset": "USDC",
            "status": "TRADING",
            "isSpotTradingAllowed": True,
        }],
        [{
            "symbol": "BTCUSDT",
            "baseAsset": "BTC",
            "quoteAsset": "USDT",
            "status": "TRADING",
            "isSpotTradingAllowed": "true",
        }],
    ],
)
def test_binance_fetch_spot_symbol_universe_rejects_incomplete_or_conflicting_metadata(symbols):
    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: json.dumps({"symbols": symbols}).encode(),
    )
    with pytest.raises(BinanceReadOnlyError):
        client.fetch_spot_symbol_universe()


def test_binance_verify_spot_symbol_trading_requires_current_trading_status():
    requests = []

    def transport(request: Request, timeout: float) -> bytes:
        requests.append(request)
        parsed = urlparse(request.full_url)
        assert request.method == "GET"
        assert parsed.netloc == "testnet.binance.vision"
        assert parsed.path == "/api/v3/exchangeInfo"
        assert parse_qs(parsed.query)["symbol"] == ["BTCUSDT"]
        return json.dumps({
            "symbols": [{
                "symbol": "BTCUSDT",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "status": "TRADING",
                "isSpotTradingAllowed": True,
            }]
        }).encode()

    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
    )
    assert client.verify_spot_symbol_trading("btcusdt") == ("BTC", "USDT")
    assert len(requests) == 1


@pytest.mark.parametrize(
    "status,spot_allowed",
    [
        ("BREAK", True),
        ("TRADING", False),
    ],
)
def test_binance_verify_spot_symbol_trading_rejects_halted_or_disabled_pair(
    status, spot_allowed
):
    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: json.dumps({
            "symbols": [{
                "symbol": "BTCUSDT",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "status": status,
                "isSpotTradingAllowed": spot_allowed,
            }]
        }).encode(),
    )
    with pytest.raises(BinanceReadOnlyError, match="not currently eligible"):
        client.verify_spot_symbol_trading("BTCUSDT")


def test_binance_testnet_exact_market_order_test_is_signed_and_non_executing():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        params = parse_qs(parsed.query)
        signature = params.pop("signature")[0]
        unsigned_query = request.full_url.split("?", 1)[1].rsplit("&signature=", 1)[0]
        expected = hmac.new(
            b"testnet-secret",
            unsigned_query.encode(),
            hashlib.sha256,
        ).hexdigest()
        headers = {key.casefold(): value for key, value in request.header_items()}
        seen.update({
            "method": request.method,
            "host": parsed.netloc,
            "path": parsed.path,
            "symbol": params["symbol"][0],
            "side": params["side"][0],
            "type": params["type"][0],
            "quantity": params["quantity"][0],
            "signature_valid": hmac.compare_digest(signature, expected),
            "api_key": headers["x-mbx-apikey"],
            "timeout": timeout,
        })
        return b"{}"

    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
        clock_ms=lambda: 1_777_000_000_000,
    )
    result = client.test_spot_order(
        symbol="btcusdt",
        side="BUY",
        order_type="MARKET",
        quantity="0.002",
    )
    assert result == {
        "validated": True,
        "matching_engine_submission": False,
        "symbol": "BTCUSDT",
        "side": "BUY",
        "order_type": "MARKET",
        "quantity": "0.002",
        "price": None,
    }
    assert seen == {
        "method": "POST",
        "host": "testnet.binance.vision",
        "path": "/api/v3/order/test",
        "symbol": "BTCUSDT",
        "side": "BUY",
        "type": "MARKET",
        "quantity": "0.002",
        "signature_valid": True,
        "api_key": "testnet-key",
        "timeout": 15.0,
    }


def test_binance_testnet_exact_limit_order_test_includes_price_and_time_in_force():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        params = parse_qs(parsed.query)
        seen.update(params)
        return b"{}"

    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
        clock_ms=lambda: 1_777_000_000_000,
    )
    result = client.test_spot_order(
        symbol="BTCUSDT",
        side="SELL",
        order_type="LIMIT",
        quantity="0.001",
        price="72000",
        time_in_force="IOC",
    )
    assert result["matching_engine_submission"] is False
    assert seen["type"] == ["LIMIT"]
    assert seen["side"] == ["SELL"]
    assert seen["quantity"] == ["0.001"]
    assert seen["price"] == ["72000"]
    assert seen["timeInForce"] == ["IOC"]


def test_binance_exact_order_test_is_restricted_to_testnet_and_rejects_bad_terms():
    production = BinanceSpotReadOnlyClient(
        "production-key",
        "production-secret",
        transport=lambda request, timeout: b"{}",
    )
    with pytest.raises(ValueError, match="Testnet"):
        production.test_spot_order(
            symbol="BTCUSDT",
            side="BUY",
            order_type="MARKET",
            quantity="0.001",
        )

    testnet = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: b"{}",
    )
    with pytest.raises(ValueError, match="quantity"):
        testnet.test_spot_order(
            symbol="BTCUSDT",
            side="BUY",
            order_type="MARKET",
            quantity="NaN",
        )
    with pytest.raises(ValueError, match="limit orders require"):
        testnet.test_spot_order(
            symbol="BTCUSDT",
            side="BUY",
            order_type="LIMIT",
            quantity="0.001",
            price="0",
        )


def test_binance_verify_spot_symbol_trading_requires_current_trading_status():
    requests = []

    def transport(request: Request, timeout: float) -> bytes:
        requests.append(request)
        parsed = urlparse(request.full_url)
        assert request.method == "GET"
        assert parsed.netloc == "testnet.binance.vision"
        assert parsed.path == "/api/v3/exchangeInfo"
        assert parse_qs(parsed.query)["symbol"] == ["BTCUSDT"]
        return json.dumps({
            "symbols": [{
                "symbol": "BTCUSDT",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "status": "TRADING",
                "isSpotTradingAllowed": True,
            }]
        }).encode()

    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
    )
    assert client.verify_spot_symbol_trading("btcusdt") == ("BTC", "USDT")
    assert len(requests) == 1


@pytest.mark.parametrize(
    "status,spot_allowed",
    [
        ("BREAK", True),
        ("TRADING", False),
    ],
)
def test_binance_verify_spot_symbol_trading_rejects_halted_or_disabled_pair(
    status, spot_allowed
):
    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: json.dumps({
            "symbols": [{
                "symbol": "BTCUSDT",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "status": status,
                "isSpotTradingAllowed": spot_allowed,
            }]
        }).encode(),
    )
    with pytest.raises(BinanceReadOnlyError, match="not currently eligible"):
        client.verify_spot_symbol_trading("BTCUSDT")


def test_binance_testnet_exact_market_order_test_is_signed_and_non_executing():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        params = parse_qs(parsed.query)
        signature = params.pop("signature")[0]
        unsigned_query = request.full_url.split("?", 1)[1].rsplit("&signature=", 1)[0]
        expected = hmac.new(
            b"testnet-secret",
            unsigned_query.encode(),
            hashlib.sha256,
        ).hexdigest()
        headers = {key.casefold(): value for key, value in request.header_items()}
        seen.update({
            "method": request.method,
            "host": parsed.netloc,
            "path": parsed.path,
            "symbol": params["symbol"][0],
            "side": params["side"][0],
            "type": params["type"][0],
            "quantity": params["quantity"][0],
            "signature_valid": hmac.compare_digest(signature, expected),
            "api_key": headers["x-mbx-apikey"],
            "timeout": timeout,
        })
        return b"{}"

    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
        clock_ms=lambda: 1_777_000_000_000,
    )
    result = client.test_spot_order(
        symbol="btcusdt",
        side="BUY",
        order_type="MARKET",
        quantity="0.002",
    )
    assert result == {
        "validated": True,
        "matching_engine_submission": False,
        "symbol": "BTCUSDT",
        "side": "BUY",
        "order_type": "MARKET",
        "quantity": "0.002",
        "price": None,
    }
    assert seen == {
        "method": "POST",
        "host": "testnet.binance.vision",
        "path": "/api/v3/order/test",
        "symbol": "BTCUSDT",
        "side": "BUY",
        "type": "MARKET",
        "quantity": "0.002",
        "signature_valid": True,
        "api_key": "testnet-key",
        "timeout": 15.0,
    }


def test_binance_testnet_exact_limit_order_test_includes_price_and_time_in_force():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        params = parse_qs(parsed.query)
        seen.update(params)
        return b"{}"

    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
        clock_ms=lambda: 1_777_000_000_000,
    )
    result = client.test_spot_order(
        symbol="BTCUSDT",
        side="SELL",
        order_type="LIMIT",
        quantity="0.001",
        price="72000",
        time_in_force="IOC",
    )
    assert result["matching_engine_submission"] is False
    assert seen["type"] == ["LIMIT"]
    assert seen["side"] == ["SELL"]
    assert seen["quantity"] == ["0.001"]
    assert seen["price"] == ["72000"]
    assert seen["timeInForce"] == ["IOC"]


def test_binance_exact_order_test_is_restricted_to_testnet_and_rejects_bad_terms():
    production = BinanceSpotReadOnlyClient(
        "production-key",
        "production-secret",
        transport=lambda request, timeout: b"{}",
    )
    with pytest.raises(ValueError, match="Testnet"):
        production.test_spot_order(
            symbol="BTCUSDT",
            side="BUY",
            order_type="MARKET",
            quantity="0.001",
        )

    testnet = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: b"{}",
    )
    with pytest.raises(ValueError, match="quantity"):
        testnet.test_spot_order(
            symbol="BTCUSDT",
            side="BUY",
            order_type="MARKET",
            quantity="NaN",
        )
    with pytest.raises(ValueError, match="limit orders require"):
        testnet.test_spot_order(
            symbol="BTCUSDT",
            side="BUY",
            order_type="LIMIT",
            quantity="0.001",
            price="0",
        )


def test_binance_fetch_spot_symbol_universe_rejects_empty_tradable_market_set():
    client = BinanceSpotReadOnlyClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: b'{"symbols":[{"symbol":"LTCUSDT","baseAsset":"LTC","quoteAsset":"USDT","status":"BREAK","isSpotTradingAllowed":false}]}',
    )
    with pytest.raises(BinanceReadOnlyError, match="no tradable Spot symbols"):
        client.fetch_spot_symbol_universe()
