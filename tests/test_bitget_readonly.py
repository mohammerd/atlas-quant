import base64
import hashlib
import hmac
import json
from urllib.parse import urlparse
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from atlas_quant.execution.bitget_readonly import (
    BitgetReadOnlyError,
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


def test_bitget_account_info_verifies_read_only_permissions_and_ip_whitelist():
    calls = []

    def transport(request: Request, timeout: float) -> bytes:
        calls.append(request.method)
        return json.dumps({
            "code": "00000",
            "msg": "success",
            "data": {
                "permType": "read-only",
                "permissions": ["uta_mgt"],
                "ips": "203.0.113.10",
            },
        }).encode()

    client = BitgetUTAReadOnlyClient("key", "secret", "passphrase", transport=transport)
    report = client.verify_read_only_permissions()
    assert report["trade_permission"] is False
    assert report["withdraw_permission"] is False
    assert report["ip_whitelist_configured"] is True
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


def test_bitget_permission_verification_requires_management_scope_and_ip_whitelist():
    cases = [
        {"permType": "read-only", "permissions": ["uta_trade"], "ips": "203.0.113.10"},
        {"permType": "read-only", "permissions": ["uta_mgt"], "ips": ""},
        {"permType": "read-only", "permissions": ["uta_mgt"], "ips": None},
    ]
    for data in cases:
        payload = {"code": "00000", "msg": "success", "data": data}
        client = BitgetUTAReadOnlyClient(
            "key", "secret", "passphrase",
            transport=lambda request, timeout, body=payload: json.dumps(body).encode(),
        )
        with pytest.raises(BitgetReadOnlyError, match="UTA management|IP whitelist"):
            client.verify_read_only_permissions()


@pytest.mark.parametrize("perm_type,permissions", [
    ("read-and-write", ["uta_mgt"]),
    ("read-only", ["uta_mgt", "uta_trade"]),
    ("read-only", ["uta_mgt", "withdraw"]),
])
def test_bitget_permission_verification_fails_closed(perm_type, permissions):
    payload = {
        "code": "00000", "msg": "success",
        "data": {"permType": perm_type, "permissions": permissions, "ips": ""},
    }
    client = BitgetUTAReadOnlyClient(
        "key", "secret", "passphrase",
        transport=lambda request, timeout: json.dumps(payload).encode(),
    )
    with pytest.raises(BitgetReadOnlyError, match="read-only|non-read"):
        client.verify_read_only_permissions()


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
