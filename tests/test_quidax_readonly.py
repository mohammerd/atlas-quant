import json
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request

import pytest

from atlas_quant.execution.quidax_readonly import (
    QuidaxReadOnlyClient,
    QuidaxReadOnlyError,
)


def test_quidax_market_reads_are_public_get_requests():
    calls = []

    def transport(request: Request, timeout: float) -> bytes:
        calls.append(request)
        assert timeout == 15.0
        if urlparse(request.full_url).path.endswith("/markets"):
            return b'{"status":"success","data":[{"id":"btcusdt"}]}'
        return b'{"status":"success","data":[{"market":"btcusdt","last":"100"}]}'

    client = QuidaxReadOnlyClient("private-key", transport=transport)
    markets = client.fetch_markets()
    tickers = client.fetch_market_tickers()

    assert markets["data"][0]["id"] == "btcusdt"
    assert tickers["data"][0]["last"] == "100"
    assert [request.method for request in calls] == ["GET", "GET"]
    assert all("authorization" not in {k.casefold() for k, _ in r.header_items()} for r in calls)


def test_quidax_wallet_and_order_reads_use_bearer_auth_and_preserve_raw_balances():
    calls = []

    def transport(request: Request, timeout: float) -> bytes:
        calls.append(request)
        path = urlparse(request.full_url).path
        if path.endswith("/wallets"):
            payload = {
                "status": "success",
                "data": [
                    {
                        "currency": "usdt",
                        "balance": "100.25",
                        "locked": "10.25",
                        "staked": "0.0",
                    }
                ],
            }
        elif path.endswith("/wallets/usdt"):
            payload = {
                "status": "success",
                "data": {
                    "currency": "usdt",
                    "balance": "100.25",
                    "locked": "10.25",
                    "staked": "0.0",
                },
            }
        elif path.endswith("/orders"):
            payload = {"status": "success", "data": [{"id": "order123", "status": "wait"}]}
        else:
            payload = {"status": "success", "data": {"id": "order123", "status": "wait"}}
        return json.dumps(payload).encode()

    client = QuidaxReadOnlyClient("merchant-api-token", transport=transport)
    wallets = client.fetch_wallets()
    wallet = client.fetch_wallet("USDT")
    orders = client.fetch_orders_page("BTCUSDT", state="wait")
    order = client.fetch_order("order123")

    assert wallets[0]["balance"] == "100.25"
    assert wallets[0]["locked"] == "10.25"
    # The client deliberately does not infer spendable balance from these fields.
    assert wallet["balance"] == "100.25"
    assert orders["data"][0]["id"] == "order123"
    assert order["id"] == "order123"
    assert all(request.method == "GET" for request in calls)
    for request in calls:
        headers = {k.casefold(): v for k, v in request.header_items()}
        assert headers["authorization"] == "Bearer merchant-api-token"
        assert urlparse(request.full_url).path.startswith("/exchange-open-api/api/v1/users/me/")


def test_quidax_order_query_is_validated_and_url_encoded():
    seen = []

    def transport(request: Request, timeout: float) -> bytes:
        seen.append(urlparse(request.full_url))
        return b'{"status":"success","data":[]}'

    client = QuidaxReadOnlyClient("token", transport=transport)
    client.fetch_orders_page("BTCUSDT", state="partial_active", order_by="desc")
    query = parse_qs(seen[0].query)

    assert query == {
        "market": ["btcusdt"],
        "state": ["partial_active"],
        "order_by": ["desc"],
    }
    with pytest.raises(ValueError, match="market"):
        client.fetch_orders_page("../orders")
    with pytest.raises(ValueError, match="documented Quidax order state"):
        client.fetch_orders_page("btcusdt", state="withdraw")
    with pytest.raises(ValueError, match="order_by"):
        client.fetch_orders_page("btcusdt", order_by="newest")


def test_quidax_rejects_path_injection_and_unsupported_private_routes():
    client = QuidaxReadOnlyClient("token", transport=lambda request, timeout: b'{"status":"success","data":{}}')
    with pytest.raises(ValueError, match="currency"):
        client.fetch_wallet("../withdraw")
    with pytest.raises(ValueError, match="order_id"):
        client.fetch_order("../withdraw")
    with pytest.raises(ValueError, match="order_id"):
        client.fetch_order("..")
    with pytest.raises(ValueError, match="unsupported Quidax read-only path"):
        client._get("/users/me/withdraws", authenticated=True)
    assert not hasattr(client, "create_order")
    assert not hasattr(client, "submit_order")
    assert not hasattr(client, "cancel_order")
    assert not hasattr(client, "withdraw")
    assert not hasattr(client, "create_payment_address")


def test_quidax_client_redacts_credentials_and_sanitizes_provider_errors():
    def http_failure(request: Request, timeout: float) -> bytes:
        raise HTTPError(request.full_url, 401, "unauthorized token merchant-secret", {}, None)

    client = QuidaxReadOnlyClient(
        "merchant-secret",
        transport=http_failure,
    )
    with pytest.raises(QuidaxReadOnlyError, match="HTTP status 401") as exc:
        client.fetch_wallets()
    assert "merchant-secret" not in str(exc.value)
    assert "merchant-secret" not in repr(client)

    bad_json = QuidaxReadOnlyClient("token", transport=lambda request, timeout: b"not-json")
    with pytest.raises(QuidaxReadOnlyError, match="non-JSON"):
        bad_json.fetch_markets()


def test_quidax_wallet_response_rejects_unexpected_or_failed_payload():
    malformed = QuidaxReadOnlyClient(
        "token",
        transport=lambda request, timeout: b'{"status":"success","data":{"wallet":"not-a-list"}}',
    )
    with pytest.raises(QuidaxReadOnlyError, match="unexpected wallets"):
        malformed.fetch_wallets()

    failed = QuidaxReadOnlyClient(
        "token",
        transport=lambda request, timeout: b'{"status":"error","message":"private error details"}',
    )
    with pytest.raises(QuidaxReadOnlyError, match="rejected"):
        failed.fetch_wallets()


def test_quidax_client_validates_api_key_and_timeout_and_loads_environment(monkeypatch):
    with pytest.raises(ValueError, match="API key"):
        QuidaxReadOnlyClient("")
    with pytest.raises(ValueError, match="positive"):
        QuidaxReadOnlyClient("token", timeout=0)
    monkeypatch.delenv("QUIDAX_API_KEY", raising=False)
    with pytest.raises(ValueError, match="QUIDAX_API_KEY"):
        QuidaxReadOnlyClient.from_environment()

    monkeypatch.setenv("QUIDAX_API_KEY", "test-token")
    client = QuidaxReadOnlyClient.from_environment(
        timeout=3,
    )
    assert "test-token" not in repr(client)
    assert "timeout=3" in repr(client)
