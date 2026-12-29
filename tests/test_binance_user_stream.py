import base64
import hashlib
import hmac
import json
from decimal import Decimal

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from atlas_quant.execution.binance_readonly import BinanceSpotReadOnlyClient
from atlas_quant.execution.binance_user_stream import (
    BinanceUserDataStreamError,
    parse_binance_spot_user_data_message,
)


def test_signed_user_data_subscription_uses_canonical_hmac_payload():
    client = BinanceSpotReadOnlyClient(
        "test-api-key",
        "test-api-secret",
        environment="testnet",
        clock_ms=lambda: 1_777_000_123_456,
    )

    message = client.build_user_data_stream_subscription(request_id="atlas-stream-1")

    assert message["id"] == "atlas-stream-1"
    assert message["method"] == "userDataStream.subscribe.signature"
    params = message["params"]
    assert params["apiKey"] == "test-api-key"
    assert params["recvWindow"] == 5000
    assert params["timestamp"] == 1_777_000_123_456
    signing_payload = (
        "apiKey=test-api-key&recvWindow=5000&timestamp=1777000123456"
    )
    expected = hmac.new(
        b"test-api-secret", signing_payload.encode(), hashlib.sha256
    ).hexdigest()
    assert hmac.compare_digest(params["signature"], expected)
    assert "filter" not in params


def test_signed_user_data_subscription_supports_ed25519_credentials():
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    client = BinanceSpotReadOnlyClient(
        "ed25519-test-key",
        private_pem,
        key_type="ed25519",
        environment="testnet",
        clock_ms=lambda: 1_777_000_000_000,
    )

    message = client.build_user_data_stream_subscription(request_id="atlas-ed25519")
    params = message["params"]
    signing_payload = "apiKey=ed25519-test-key&recvWindow=5000&timestamp=1777000000000"
    signature = base64.b64decode(params["signature"])
    private_key.public_key().verify(signature, signing_payload.encode())


@pytest.mark.parametrize(
    ("request_id", "recv_window_ms"),
    [
        ("", 5000),
        ("x" * 37, 5000),
        ("valid", 0),
        ("valid", 60_001),
        ("valid", True),
    ],
)
def test_signed_user_data_subscription_rejects_invalid_options(request_id, recv_window_ms):
    client = BinanceSpotReadOnlyClient(
        "test-api-key",
        "test-api-secret",
        environment="testnet",
        clock_ms=lambda: 1_777_000_000_000,
    )
    with pytest.raises(ValueError):
        client.build_user_data_stream_subscription(
            request_id=request_id,
            recv_window_ms=recv_window_ms,
        )


def test_subscription_acknowledgement_is_not_counted_as_account_activity():
    message = {
        "id": "atlas-stream-1",
        "status": 200,
        "result": {"subscriptionId": 7},
    }
    assert parse_binance_spot_user_data_message(json.dumps(message)) is None


def test_execution_report_trade_normalizes_fill_fee_and_stable_dedupe_key():
    payload = {
        "e": "executionReport",
        "E": 1_777_000_000_111,
        "s": "BTCUSDT",
        "c": "atlas-order-0001",
        "S": "BUY",
        "o": "MARKET",
        "f": "GTC",
        "q": "0.01000000",
        "p": "0.00000000",
        "C": "",
        "x": "TRADE",
        "X": "FILLED",
        "r": "NONE",
        "i": 101,
        "l": "0.01000000",
        "z": "0.01000000",
        "L": "60000.00",
        "n": "0.00001000",
        "N": "BTC",
        "T": 1_777_000_000_100,
        "t": 202,
        "I": 303,
        "m": False,
    }
    frame = {"subscriptionId": 7, "event": payload}

    event = parse_binance_spot_user_data_message(json.dumps(frame))
    repeated = parse_binance_spot_user_data_message(json.dumps(frame))

    assert event is not None
    assert event.subscription_id == 7
    assert event.event_type == "executionReport"
    assert event.order_update is not None
    assert event.order_update.order_id == "101"
    assert event.order_update.client_order_id == "atlas-order-0001"
    assert event.order_update.order_status == "FILLED"
    assert event.fill is not None
    assert event.fill.trade_id == "202"
    assert event.fill.quantity == Decimal("0.01000000")
    assert event.fill.price == Decimal("60000.00")
    assert event.fill.quote_quantity == Decimal("600.0000000000000000")
    assert event.fill.commission == Decimal("0.00001000")
    assert event.fill.commission_asset == "BTC"
    assert repeated is not None and repeated.dedupe_key == event.dedupe_key
    assert event.to_payload()["fill"]["commission_asset"] == "BTC"


def test_execution_report_non_trade_lifecycle_event_has_no_fill():
    event = parse_binance_spot_user_data_message({
        "e": "executionReport",
        "E": 1_777_000_000_111,
        "s": "ETHUSDT",
        "c": "external-order",
        "S": "SELL",
        "o": "LIMIT",
        "x": "NEW",
        "X": "NEW",
        "q": "0.5",
        "z": "0",
        "i": 700,
        "T": 1_777_000_000_110,
        "t": -1,
    })

    assert event is not None
    assert event.order_update is not None
    assert event.order_update.execution_type == "NEW"
    assert event.fill is None


def test_outbound_account_position_requires_unique_exact_asset_balances():
    event = parse_binance_spot_user_data_message({
        "subscriptionId": 3,
        "event": {
            "e": "outboundAccountPosition",
            "E": 1_777_000_000_111,
            "u": 1_777_000_000_100,
            "B": [
                {"a": "BTC", "f": "0.10000000", "l": "0"},
                {"a": "USDT", "f": "500.00", "l": "25.00"},
            ],
        },
    })

    assert event is not None
    assert event.transaction_time_ms == 1_777_000_000_100
    assert [(item.asset, item.free, item.locked) for item in event.balances] == [
        ("BTC", Decimal("0.10000000"), Decimal("0")),
        ("USDT", Decimal("500.00"), Decimal("25.00")),
    ]


def test_retired_listen_key_expiry_event_is_not_accepted_by_signature_stream_parser():
    with pytest.raises(BinanceUserDataStreamError):
        parse_binance_spot_user_data_message({
            "e": "listenKeyExpired",
            "E": 1_777_000_000_222,
        })


def test_balance_update_keeps_signed_amount_and_event_termination_is_a_gap_marker():
    balance = parse_binance_spot_user_data_message({
        "e": "balanceUpdate",
        "E": 1_777_000_000_111,
        "a": "USDT",
        "d": "-12.50",
        "T": 1_777_000_000_100,
    })
    terminated = parse_binance_spot_user_data_message({
        "e": "eventStreamTerminated",
        "E": 1_777_000_000_222,
    })

    assert balance is not None
    assert balance.balance_asset == "USDT"
    assert balance.balance_delta == Decimal("-12.50")
    assert terminated is not None
    assert terminated.is_termination is True


@pytest.mark.parametrize(
    "message",
    [
        "{",
        "null",
        {"subscriptionId": True, "event": {"e": "balanceUpdate", "E": 1, "a": "USDT", "d": "1"}},
        {"e": "executionReport", "E": 1, "s": "bad symbol", "c": "id"},
        {
            "e": "outboundAccountPosition",
            "E": 1,
            "B": [
                {"a": "BTC", "f": "1", "l": "0"},
                {"a": "BTC", "f": "2", "l": "0"},
            ],
        },
        {"e": "balanceUpdate", "E": 1, "a": "USDT", "d": "NaN"},
    ],
)
def test_user_data_stream_rejects_malformed_or_inconsistent_events(message):
    with pytest.raises(BinanceUserDataStreamError):
        parse_binance_spot_user_data_message(message)
