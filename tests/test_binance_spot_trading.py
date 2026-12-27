import json
from urllib.parse import parse_qs, urlparse
from urllib.request import Request

import pytest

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
