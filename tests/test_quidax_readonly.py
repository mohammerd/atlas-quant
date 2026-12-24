import json
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from atlas_quant.execution.quidax_readonly import (
    QuidaxReadOnlyClient,
    QuidaxReadOnlyError,
)


def test_wallet_request_uses_main_account_get_and_bearer_auth():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        seen["method"] = request.method
        seen["url"] = request.full_url
        seen["authorization"] = request.get_header("Authorization")
        seen["timeout"] = timeout
        return json.dumps({"status": "success", "data": [{"currency": "usdt"}]}).encode()

    client = QuidaxReadOnlyClient("private-test-token", timeout=4.0, transport=transport)
    result = client.fetch_wallets()

    assert result["status"] == "success"
    assert seen == {
        "method": "GET",
        "url": "https://openapi.quidax.io/exchange-open-api/api/v1/users/me/wallets",
        "authorization": "Bearer private-test-token",
        "timeout": 4.0,
    }
    assert "private-test-token" not in repr(client)
    assert not hasattr(client, "create_order")
    assert not hasattr(client, "submit_order")
    assert not hasattr(client, "withdraw")


def test_order_lookup_is_get_only_and_encodes_order_id():
    seen = {}

    def transport(request: Request, timeout: float) -> bytes:
        seen["method"] = request.method
        seen["url"] = request.full_url
        return b'{"status":"success","data":{"id":"order-1"}}'

    client = QuidaxReadOnlyClient("test-token", transport=transport)
    result = client.fetch_order("order-1")

    assert result["data"]["id"] == "order-1"
    assert seen["method"] == "GET"
    assert seen["url"].endswith("/users/me/orders/order-1")


@pytest.mark.parametrize("bad_id", ["", "../other", "order/id", "bad id"])
def test_order_lookup_rejects_path_injection(bad_id):
    client = QuidaxReadOnlyClient("test-token", transport=lambda request, timeout: b"{}")
    with pytest.raises(ValueError, match="safe identifier"):
        client.fetch_order(bad_id)


def test_client_rejects_http_errors_without_leaking_credentials():
    def transport(request: Request, timeout: float) -> bytes:
        raise HTTPError(request.full_url, 401, "unauthorized", {}, None)

    client = QuidaxReadOnlyClient("secret-token", transport=transport)
    with pytest.raises(QuidaxReadOnlyError, match="HTTP status 401") as exc:
        client.fetch_wallets()

    assert "secret-token" not in str(exc.value)


def test_client_rejects_non_json_and_api_level_error():
    client = QuidaxReadOnlyClient("test-token", transport=lambda request, timeout: b"not-json")
    with pytest.raises(QuidaxReadOnlyError, match="non-JSON"):
        client.fetch_wallets()

    client = QuidaxReadOnlyClient(
        "test-token",
        transport=lambda request, timeout: b'{"status":"error","message":"bad key"}',
    )
    with pytest.raises(QuidaxReadOnlyError, match="rejected"):
        client.fetch_wallets()


def test_client_requires_token_and_positive_timeout():
    with pytest.raises(ValueError, match="non-empty"):
        QuidaxReadOnlyClient(" ")

    with pytest.raises(ValueError, match="positive"):
        QuidaxReadOnlyClient("test-token", timeout=0)
