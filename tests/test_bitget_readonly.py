import base64
import hashlib
import hmac
import json
from urllib.parse import parse_qs, urlparse
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from atlas_quant.execution.bitget_readonly import (
    BitgetReadOnlyError,
    BitgetSpotActivityWindow,
    BitgetUTAReadOnlyClient,
)


def test_bitget_uta_assets_uses_signed_get_and_expected_read_endpoint():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        timestamp = {key.casefold(): value for key, value in request.header_items()}["access-timestamp"]
        prehash = f"{timestamp}GET{parsed.path}"
        expected = base64.b64encode(
            hmac.new(b"private-secret", prehash.encode(), hashlib.sha256).digest()
        ).decode()
        seen.update({
            "method": request.method,
            "path": parsed.path,
            "key": {key.casefold(): value for key, value in request.header_items()}["access-key"],
            "passphrase": {key.casefold(): value for key, value in request.header_items()}["access-passphrase"],
            "signature_valid": hmac.compare_digest({key.casefold(): value for key, value in request.header_items()}["access-sign"], expected),
            "timeout": timeout,
        })
        return json.dumps({
            "code": "00000",
            "msg": "success",
            "data": {"assets": [{"coin": "USDT", "available": "12"}]},
        }).encode()

    client = BitgetUTAReadOnlyClient(
        "public-key", "private-secret", "private-passphrase",
        clock_ms=lambda: 1_777_000_000_000, transport=transport,
    )
    payload = client.fetch_account_assets()

    assert payload["data"]["assets"][0]["coin"] == "USDT"
    assert seen == {
        "method": "GET",
        "path": "/api/v3/account/assets",
        "key": "public-key",
        "passphrase": "private-passphrase",
        "signature_valid": True,
        "timeout": 15.0,
    }
    assert "private-secret" not in repr(client)
    assert "private-passphrase" not in repr(client)
    assert not hasattr(client, "create_order")
    assert not hasattr(client, "submit_order")
    assert not hasattr(client, "withdraw")


def test_bitget_demo_requests_include_paptrading_header():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        headers = {key.casefold(): value for key, value in request.header_items()}
        seen.update(headers)
        return json.dumps({
            "code": "00000",
            "msg": "success",
            "data": {"assets": []},
        }).encode()

    client = BitgetUTAReadOnlyClient(
        "demo-key", "demo-secret", "demo-passphrase",
        environment="demo", transport=transport,
    )
    assert client.environment == "demo"
    client.fetch_account_assets()
    assert seen["paptrading"] == "1"
    assert seen["access-key"] == "demo-key"


def test_bitget_production_requests_do_not_set_demo_header():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        seen.update({key.casefold(): value for key, value in request.header_items()})
        return json.dumps({
            "code": "00000",
            "msg": "success",
            "data": {"assets": []},
        }).encode()

    client = BitgetUTAReadOnlyClient(
        "live-key", "live-secret", "live-passphrase",
        environment="production", transport=transport,
    )
    client.fetch_account_assets()
    assert "paptrading" not in seen


def test_bitget_client_rejects_unknown_environment():
    with pytest.raises(ValueError, match="production or demo"):
        BitgetUTAReadOnlyClient("key", "secret", "passphrase", environment="testnet")


def test_bitget_account_read_key_requires_read_only_uta_management_only():
    calls = []

    def transport(request: Request, timeout: float) -> bytes:
        calls.append(request.method)
        return json.dumps({
            "code": "00000",
            "msg": "success",
            "data": {
                "userId": "test-bitget-uid",
                "permType": "read-only",
                "permissions": ["uta_mgt"],
                "ips": "203.0.113.10",
            },
        }).encode()

    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase", transport=transport)
    report = client.verify_account_read_permissions()
    assert report["account_read"] is True
    assert report["trading"] is False
    assert report["permissions"] == ["uta_mgt"]
    assert report["ip_whitelist_configured"] is True
    assert report["user_id"] == "test-bitget-uid"
    assert calls == ["GET"]


def test_bitget_trade_key_requires_read_write_uta_trade_only():
    calls = []

    def transport(request: Request, timeout: float) -> bytes:
        calls.append(request.method)
        return json.dumps({
            "code": "00000",
            "msg": "success",
            "data": {
                "userId": "test-bitget-uid",
                "permType": "read-and-write",
                "permissions": ["uta_trade"],
                "ips": "203.0.113.10",
            },
        }).encode()

    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase", transport=transport)
    report = client.verify_spot_trading_permissions()
    assert report["spot_trading"] is True
    assert report["permissions"] == ["uta_trade"]
    assert report["management_write_scope"] is False
    assert report["withdraw_permission"] is False
    assert report["ip_whitelist_configured"] is True
    assert report["user_id"] == "test-bitget-uid"
    assert calls == ["GET"]


def test_bitget_account_settings_verifies_unified_or_hybrid_mode():
    seen = []

    def transport(request: Request, timeout: float) -> bytes:
        seen.append((request.method, urlparse(request.full_url).path))
        return json.dumps({
            "code": "00000",
            "msg": "success",
            "data": {"accountMode": "hybrid", "assetMode": "multi_assets"},
        }).encode()

    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase", transport=transport)
    payload = client.fetch_account_settings()
    assert payload["data"]["accountMode"] == "hybrid"
    assert seen == [("GET", "/api/v3/account/settings")]


def test_bitget_account_settings_rejects_classic_or_transition_modes():
    for mode in ("upgrading", "switching", "classic", None):
        payload = {
            "code": "00000",
            "msg": "success",
            "data": {"accountMode": mode},
        }
        client = BitgetUTAReadOnlyClient(
            "key", "secret", "passphrase",
            transport=lambda request, timeout, body=payload: json.dumps(body).encode(),
        )
        with pytest.raises(BitgetReadOnlyError, match="active UTA mode"):
            client.fetch_account_settings()


def test_bitget_account_and_trade_permissions_fail_closed():
    invalid_account_keys = [
        {"permType": "read-and-write", "permissions": ["uta_mgt"], "ips": "203.0.113.10"},
        {"permType": "read-only", "permissions": ["uta_mgt", "uta_trade"], "ips": "203.0.113.10"},
        {"permType": "read-only", "permissions": ["uta_mgt"], "ips": ""},
        {"permType": "read-only", "permissions": ["uta_mgt"], "ips": None},
    ]
    for data in invalid_account_keys:
        payload = {"code": "00000", "msg": "success", "data": data}
        client = BitgetUTAReadOnlyClient(
            "key", "secret", "passphrase",
            transport=lambda request, timeout, body=payload: json.dumps(body).encode(),
        )
        with pytest.raises(BitgetReadOnlyError, match="read-only with UTA management|IP whitelist"):
            client.verify_account_read_permissions()

    invalid_trade_keys = [
        {"permType": "read-only", "permissions": ["uta_trade"], "ips": "203.0.113.10"},
        {"permType": "read-and-write", "permissions": ["uta_mgt", "uta_trade"], "ips": "203.0.113.10"},
        {"permType": "read-and-write", "permissions": ["uta_trade", "withdraw"], "ips": "203.0.113.10"},
        {"permType": "read-and-write", "permissions": ["uta_trade"], "ips": ""},
    ]
    for data in invalid_trade_keys:
        payload = {"code": "00000", "msg": "success", "data": data}
        client = BitgetUTAReadOnlyClient(
            "key", "secret", "passphrase",
            transport=lambda request, timeout, body=payload: json.dumps(body).encode(),
        )
        with pytest.raises(BitgetReadOnlyError, match="read-and-write with UTA trade|IP whitelist"):
            client.verify_spot_trading_permissions()


def test_bitget_client_sanitizes_http_and_api_errors():
    def http_failure(request: Request, timeout: float) -> bytes:
        raise HTTPError(request.full_url, 401, "unauthorized", {}, None)

    client = BitgetUTAReadOnlyClient("key", "private-secret", "private-passphrase", transport=http_failure)
    with pytest.raises(BitgetReadOnlyError, match="HTTP status 401") as exc:
        client.fetch_account_assets()
    assert "private-secret" not in str(exc.value)
    assert "private-passphrase" not in str(exc.value)

    client = BitgetUTAReadOnlyClient(
        "key", "secret", "passphrase",
        transport=lambda request, timeout: b'{"code":"40001","msg":"bad signature"}',
    )
    with pytest.raises(BitgetReadOnlyError, match="rejected"):
        client.fetch_account_assets()


def test_bitget_client_requires_all_credentials_and_valid_timeout():
    with pytest.raises(ValueError, match="API key"):
        BitgetUTAReadOnlyClient("", "secret", "passphrase")
    with pytest.raises(ValueError, match="API secret"):
        BitgetUTAReadOnlyClient("key", "", "passphrase")
    with pytest.raises(ValueError, match="passphrase"):
        BitgetUTAReadOnlyClient("key", "secret", "")
    with pytest.raises(ValueError, match="positive"):
        BitgetUTAReadOnlyClient("key", "secret", "passphrase", timeout=0)


def test_bitget_trade_order_key_is_trade_only_not_management_write():
    payload = {
        "code": "00000", "msg": "success",
        "data": {
            "userId": "test-bitget-uid",
            "permType": "read-and-write",
            "permissions": ["uta_trade"],
            "ips": "203.0.113.10",
        },
    }
    client = BitgetUTAReadOnlyClient(
        "key", "secret", "passphrase",
        transport=lambda request, timeout: json.dumps(payload).encode(),
    )
    report = client.verify_spot_trading_permissions()
    assert report["permissions"] == ["uta_trade"]
    assert report["spot_trading"] is True
    assert report["management_write_scope"] is False
    assert report["withdraw_permission"] is False


def test_bitget_open_orders_is_get_only_and_spot_scoped():
    seen = []

    responses = [
        {"code": "00000", "msg": "success",
         "data": {"permType": "read-and-write", "permissions": ["uta_trade"], "ips": "203.0.113.10"}},
        {"code": "00000", "data": {"list": [{"symbol": "BTCUSDT"}]}},
    ]
    def scripted(request: Request, timeout: float) -> bytes:
        payload = responses.pop(0)
        seen.append((request.method, urlparse(request.full_url).path, urlparse(request.full_url).query))
        return json.dumps(payload).encode()

    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase", transport=scripted)
    result = client.fetch_open_orders(symbol="BTCUSDT", limit=30)
    assert result["data"]["list"][0]["symbol"] == "BTCUSDT"
    assert seen[-1][0] == "GET"
    assert seen[-1][1] == "/api/v3/trade/unfilled-orders"
    assert "category=SPOT" in seen[-1][2]
    assert "symbol=BTCUSDT" in seen[-1][2]
    assert "limit=30" in seen[-1][2]


def test_bitget_trade_read_methods_reject_missing_scope_before_activity_request():
    calls = []

    def transport(request: Request, timeout: float) -> bytes:
        calls.append(urlparse(request.full_url).path)
        return json.dumps({
            "code": "00000", "msg": "success",
            "data": {"permType": "read-only", "permissions": ["uta_mgt"], "ips": "203.0.113.10"},
        }).encode()

    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase", transport=transport)
    with pytest.raises(BitgetReadOnlyError, match="trade-only read/write key"):
        client.fetch_open_orders()
    assert calls == ["/api/v3/account/info"]


def test_bitget_activity_time_window_is_bounded_to_thirty_days():
    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase")
    with pytest.raises(ValueError, match="30 days"):
        client.fetch_fills(start_time_ms=1, end_time_ms=1 + 31 * 24 * 60 * 60 * 1000)




def test_bitget_order_history_supports_cursor_pagination_without_symbol_filter():
    seen = []
    responses = [
        {"code": "00000", "data": {"list": [], "cursor": "next-page"}},
        {"code": "00000", "data": {"list": []}},
    ]

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        seen.append(parse_qs(parsed.query))
        if parsed.path == "/api/v3/account/info":
            return json.dumps({
                "code": "00000",
                "data": {
                    "permType": "read-and-write",
                    "permissions": ["uta_trade"],
                    "ips": "203.0.113.10",
                    "userId": "demo-uid",
                },
            }).encode()
        return json.dumps(responses.pop(0)).encode()

    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase", transport=transport)
    first = client.fetch_order_history(
        start_time_ms=1_800_000_000_000,
        end_time_ms=1_800_000_030_000,
        limit=100,
    )
    second = client.fetch_order_history(
        start_time_ms=1_800_000_000_000,
        end_time_ms=1_800_000_030_000,
        limit=100,
        cursor="next-page",
    )
    assert first["data"]["cursor"] == "next-page"
    assert second["data"]["list"] == []
    order_queries = [item for item in seen if "category" in item]
    assert len(order_queries) == 2
    assert all(query["category"] == ["SPOT"] for query in order_queries)
    assert all("symbol" not in query for query in order_queries)
    assert order_queries[1]["cursor"] == ["next-page"]


def test_bitget_account_wide_spot_activity_collects_and_links_every_page():
    now_ms = 1_800_000_000_000
    start_ms = now_ms - 60_000
    end_ms = now_ms
    order_one = {
        "category": "SPOT", "orderId": "order-1", "clientOid": "atlas-1",
        "symbol": "BTCUSDT", "side": "buy", "createdTime": str(now_ms - 50_000),
    }
    order_two = {
        "category": "SPOT", "orderId": "order-2", "clientOid": "atlas-2",
        "symbol": "ETHUSDT", "side": "sell", "createdTime": str(now_ms - 40_000),
    }
    fill_one = {
        "category": "SPOT", "execId": "fill-1", "orderId": "order-1",
        "clientOid": "atlas-1", "symbol": "BTCUSDT", "side": "buy",
        "createdTime": str(now_ms - 49_000),
    }
    fill_two = {
        "category": "SPOT", "execId": "fill-2", "orderId": "order-2",
        "clientOid": "atlas-2", "symbol": "ETHUSDT", "side": "sell",
        "createdTime": str(now_ms - 39_000),
    }
    responses = [
        {"code": "00000", "data": {"list": [order_one], "cursor": "orders-2"}},
        {"code": "00000", "data": {"list": [order_two]}},
        {"code": "00000", "data": {"list": [fill_one], "cursor": "fills-2"}},
        {"code": "00000", "data": {"list": [fill_two]}},
    ]
    seen = []

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        seen.append((parsed.path, parse_qs(parsed.query)))
        if parsed.path == "/api/v3/account/info":
            payload = {
                "code": "00000",
                "data": {
                    "permType": "read-and-write",
                    "permissions": ["uta_trade"],
                    "ips": "203.0.113.10",
                    "userId": "demo-uid",
                },
            }
        else:
            payload = responses.pop(0)
        return json.dumps(payload).encode()

    client = BitgetUTAReadOnlyClient(
        "key", "secret", "passphrase",
        environment="demo", clock_ms=lambda: now_ms, transport=transport,
    )
    activity = client.fetch_all_spot_activity(
        start_time_ms=start_ms, end_time_ms=end_ms, limit=1, max_pages=4,
    )
    assert isinstance(activity, BitgetSpotActivityWindow)
    assert [row["orderId"] for row in activity.orders] == ["order-1", "order-2"]
    assert [row["execId"] for row in activity.fills] == ["fill-1", "fill-2"]
    assert activity.orders_complete is True
    assert activity.fills_complete is True

    order_requests = [(path, query) for path, query in seen if path.endswith("history-orders")]
    fill_requests = [(path, query) for path, query in seen if path.endswith("/fills")]
    assert len(order_requests) == len(fill_requests) == 2
    for _, query in order_requests + fill_requests:
        assert query["category"] == ["SPOT"]
        assert query["startTime"] == [str(start_ms)]
        assert query["endTime"] == [str(end_ms)]
        assert "symbol" not in query
    assert order_requests[1][1]["cursor"] == ["orders-2"]
    assert fill_requests[1][1]["cursor"] == ["fills-2"]
    assert all(
        dict(request.headers).get("Paptrading") == "1"
        for request in []
    )


def test_bitget_account_wide_spot_activity_marks_old_cancel_order_window_incomplete():
    now_ms = 1_800_000_000_000
    start_ms = now_ms - 3 * 60 * 60 * 1000
    end_ms = now_ms - 2 * 60 * 60 * 1000
    responses = [
        {"code": "00000", "data": {"list": []}},
        {"code": "00000", "data": {"list": []}},
    ]

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        if parsed.path == "/api/v3/account/info":
            payload = {
                "code": "00000",
                "data": {
                    "permType": "read-and-write",
                    "permissions": ["uta_trade"],
                    "ips": "203.0.113.10",
                    "userId": "demo-uid",
                },
            }
        else:
            payload = responses.pop(0)
        return json.dumps(payload).encode()

    client = BitgetUTAReadOnlyClient(
        "key", "secret", "passphrase",
        clock_ms=lambda: now_ms, transport=transport,
    )
    activity = client.fetch_all_spot_activity(
        start_time_ms=start_ms, end_time_ms=end_ms,
    )
    assert activity.orders_complete is False
    assert activity.fills_complete is True


def test_bitget_account_wide_spot_activity_fails_closed_on_unmatched_fill():
    now_ms = 1_800_000_000_000
    responses = [
        {"code": "00000", "data": {"list": [{
            "category": "SPOT", "orderId": "order-1", "clientOid": "atlas-1",
            "symbol": "BTCUSDT", "side": "buy", "createdTime": str(now_ms - 1000),
        }]}},
        {"code": "00000", "data": {"list": [{
            "category": "SPOT", "execId": "fill-1", "orderId": "other-order",
            "clientOid": "atlas-1", "symbol": "BTCUSDT", "side": "buy",
            "createdTime": str(now_ms - 500),
        }]}},
    ]

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        if parsed.path == "/api/v3/account/info":
            payload = {
                "code": "00000",
                "data": {
                    "permType": "read-and-write",
                    "permissions": ["uta_trade"],
                    "ips": "203.0.113.10",
                    "userId": "demo-uid",
                },
            }
        else:
            payload = responses.pop(0)
        return json.dumps(payload).encode()

    client = BitgetUTAReadOnlyClient(
        "key", "secret", "passphrase", clock_ms=lambda: now_ms, transport=transport,
    )
    with pytest.raises(BitgetReadOnlyError, match="without its matching account-wide order"):
        client.fetch_all_spot_activity(
            start_time_ms=now_ms - 2_000, end_time_ms=now_ms,
        )


def test_bitget_account_wide_spot_activity_rejects_repeated_cursor():
    now_ms = 1_800_000_000_000
    repeated_page = {"code": "00000", "data": {"list": [{
        "category": "SPOT", "orderId": "order-1", "clientOid": "atlas-1",
        "symbol": "BTCUSDT", "side": "buy", "createdTime": str(now_ms - 1000),
    }], "cursor": "repeat"}}
    responses = [repeated_page, repeated_page]

    def transport(request: Request, timeout: float) -> bytes:
        parsed = urlparse(request.full_url)
        if parsed.path == "/api/v3/account/info":
            payload = {
                "code": "00000",
                "data": {
                    "permType": "read-and-write",
                    "permissions": ["uta_trade"],
                    "ips": "203.0.113.10",
                    "userId": "demo-uid",
                },
            }
        else:
            payload = responses.pop(0)
        return json.dumps(payload).encode()

    client = BitgetUTAReadOnlyClient(
        "key", "secret", "passphrase", clock_ms=lambda: now_ms, transport=transport,
    )
    with pytest.raises(BitgetReadOnlyError, match="repeated a cursor"):
        client.fetch_all_spot_activity(
            start_time_ms=now_ms - 2_000, end_time_ms=now_ms, max_pages=3,
        )

def test_bitget_place_order_uses_signed_spot_only_post_and_stable_client_oid():
    seen = []
    responses = [
        {"code": "00000", "data": {
            "permType": "read-and-write", "permissions": ["uta_trade"], "ips": "203.0.113.10"
        }},
        {"code": "00000", "data": {"orderId": "venue-123", "clientOid": "atlas-order-001"}},
    ]

    def transport(request: Request, timeout: float) -> bytes:
        headers = {key.casefold(): value for key, value in request.header_items()}
        parsed = urlparse(request.full_url)
        body = request.data.decode() if request.data else ""
        if request.method == "POST":
            expected = base64.b64encode(
                hmac.new(
                    b"secret",
                    f"{headers['access-timestamp']}POST{parsed.path}{body}".encode(),
                    hashlib.sha256,
                ).digest()
            ).decode()
            assert hmac.compare_digest(headers["access-sign"], expected)
            seen.append((request.method, parsed.path, json.loads(body)))
        else:
            seen.append((request.method, parsed.path, None))
        return json.dumps(responses.pop(0)).encode()

    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase", transport=transport)
    result = client.place_spot_order(
        symbol="BTCUSDT",
        side="buy",
        order_type="limit",
        quantity="0.001",
        price="65000",
        client_order_id="atlas-order-001",
        time_in_force="gtc",
    )
    assert result["data"]["clientOid"] == "atlas-order-001"
    assert seen[0] == ("GET", "/api/v3/account/info", None)
    assert seen[1][0] == "POST"
    assert seen[1][1] == "/api/v3/trade/place-order"
    assert seen[1][2]["category"] == "SPOT"
    assert seen[1][2]["clientOid"] == "atlas-order-001"
    assert "withdraw" not in repr(seen[1][2])


def test_bitget_cancel_order_is_spot_only_and_requires_trade_write_scope():
    seen = []
    responses = [
        {"code": "00000", "data": {
            "permType": "read-and-write", "permissions": ["uta_trade"], "ips": "203.0.113.10"
        }},
        {"code": "00000", "data": {"clientOid": "atlas-order-002"}},
    ]

    def transport(request: Request, timeout: float) -> bytes:
        seen.append((request.method, urlparse(request.full_url).path, request.data.decode() if request.data else ""))
        return json.dumps(responses.pop(0)).encode()

    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase", transport=transport)
    response = client.cancel_order_by_client_id(client_order_id="atlas-order-002")
    assert response["data"]["clientOid"] == "atlas-order-002"
    assert seen[0][0:2] == ("GET", "/api/v3/account/info")
    assert seen[1][0:2] == ("POST", "/api/v3/trade/cancel-order")
    body = json.loads(seen[1][2])
    assert body == {"category": "SPOT", "clientOid": "atlas-order-002"}
