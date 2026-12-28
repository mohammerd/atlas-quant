from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest

from atlas_quant.api.execution_risk import (
    SpotValuationError,
    build_binance_spot_account_valuation,
    required_binance_spot_symbols,
)
from atlas_quant.execution.binance_readonly import (
    BinanceReadOnlyError,
    BinanceSpotClient,
    BinanceSpotPriceSnapshot,
)
from atlas_quant.execution.mandates import MandateAccountSnapshot


NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
CONNECTION_ID = "00000000-0000-4000-8000-000000000001"
FINGERPRINT = "a" * 64


def account_payload():
    return {
        "accountType": "SPOT",
        "canTrade": True,
        "permissions": ["SPOT"],
        "balances": [
            {"asset": "BTC", "free": "0.1", "locked": "0.02"},
            {"asset": "BNB", "free": "2", "locked": "0.5"},
            {"asset": "USDT", "free": "100", "locked": "50"},
            {"asset": "ZERO", "free": "0", "locked": "0"},
        ],
    }


def price_map():
    return {
        "BTCUSDT": Decimal("60000"),
        "BNBUSDT": Decimal("500"),
    }


def build(account=None, prices=None, **changes):
    values = {
        "instrument_id": "BTC/USDT",
        "quote_currency": "USDT",
        "account_connection_id": CONNECTION_ID,
        "account_credential_fingerprint": FINGERPRINT,
        "now": NOW,
        "max_market_data_age_seconds": 30,
    }
    mark_time = changes.pop("market_data_at", NOW - timedelta(seconds=2))
    environment = changes.pop("price_environment", "testnet")
    values.update(changes)
    marks = price_map() if prices is None else prices
    snapshot = BinanceSpotPriceSnapshot(
        environment=environment,
        retrieved_at=mark_time,
        prices=tuple(sorted(marks.items())),
    )
    return build_binance_spot_account_valuation(
        account_payload() if account is None else account,
        snapshot,
        **values,
    )


def test_required_symbols_cover_every_non_quote_holding_and_target_pair():
    assert required_binance_spot_symbols(
        account_payload(),
        instrument_id="ETH/USDT",
        quote_currency="USDT",
    ) == ("BNBUSDT", "BTCUSDT", "ETHUSDT")


def test_valuation_includes_locked_balances_but_only_free_units_are_sellable():
    valuation = build()

    assert valuation.instrument_id == "BTC/USDT"
    assert valuation.quote_currency == "USDT"
    assert valuation.current_price == Decimal("60000")
    assert valuation.total_equity == Decimal("8600")
    assert valuation.current_gross_exposure == Decimal("8450")
    assert valuation.available_quote_balance == Decimal("100")
    assert valuation.current_position_quantity == Decimal("0.12")
    assert valuation.available_position_quantity == Decimal("0.1")
    assert valuation.current_position_notional == Decimal("7200")
    assert valuation.available_position_notional == Decimal("6000")
    assert valuation.account_connection_id == CONNECTION_ID
    assert valuation.account_credential_fingerprint == FINGERPRINT

    snapshot = valuation.to_mandate_account_snapshot(
        daily_loss=Decimal("12.50"),
        orders_today=2,
    )
    assert snapshot.current_position_notional == Decimal("7200")
    assert snapshot.available_position_notional == Decimal("6000")
    assert snapshot.daily_loss == Decimal("12.50")
    assert snapshot.orders_today == 2

    unknown_history = valuation.to_mandate_account_snapshot(
        daily_loss=None,
        orders_today=None,
    )
    assert unknown_history.daily_loss is None
    assert unknown_history.orders_today is None


def test_target_pair_must_be_priced_even_when_the_account_holds_no_base_asset():
    valuation = build(
        instrument_id="ETH/USDT",
        prices={
            "BTCUSDT": Decimal("60000"),
            "BNBUSDT": Decimal("500"),
            "ETHUSDT": Decimal("3000"),
        },
    )
    assert valuation.current_price == Decimal("3000")
    assert valuation.current_position_quantity == 0
    assert valuation.available_position_notional == 0


def test_any_unpriced_nonzero_account_asset_blocks_total_equity_valuation():
    with pytest.raises(SpotValuationError, match="BNBUSDT"):
        build(prices={"BTCUSDT": Decimal("60000")})


def test_stale_or_future_market_data_blocks_valuation():
    with pytest.raises(SpotValuationError, match="stale"):
        build(market_data_at=NOW - timedelta(minutes=2))
    with pytest.raises(SpotValuationError, match="future-dated"):
        build(market_data_at=NOW + timedelta(seconds=1))


def test_production_mark_snapshot_is_rejected_by_testnet_risk_valuation():
    with pytest.raises(SpotValuationError, match="Testnet marks only"):
        build(price_environment="production")


def test_invalid_account_scope_and_permissions_fail_closed():
    account = account_payload()
    account["canTrade"] = False
    with pytest.raises(SpotValuationError, match="trade-enabled"):
        build(account=account)

    account = account_payload()
    account["permissions"] = ["MARGIN"]
    with pytest.raises(SpotValuationError, match="SPOT"):
        build(account=account)


def test_duplicate_assets_and_invalid_balance_decimals_fail_closed():
    account = account_payload()
    account["balances"].append({"asset": "BTC", "free": "1", "locked": "0"})
    with pytest.raises(SpotValuationError, match="duplicate BTC"):
        build(account=account)

    account = account_payload()
    account["balances"][0]["free"] = "NaN"
    with pytest.raises(SpotValuationError, match="BTC.free"):
        build(account=account)


def test_valuation_rejects_wrong_instrument_quote_and_incomplete_account_identity():
    with pytest.raises(SpotValuationError, match="quote currency"):
        build(instrument_id="BTC/USD")
    with pytest.raises(SpotValuationError, match="fingerprint"):
        build(account_credential_fingerprint="not-a-fingerprint")


def test_quote_balance_is_not_invented_when_account_has_no_quote_asset():
    account = account_payload()
    account["balances"] = account["balances"][:2]
    valuation = build(account=account)
    assert valuation.available_quote_balance == 0


def test_mandate_snapshot_rejects_sellable_position_above_total_position():
    with pytest.raises(ValueError, match="cannot exceed"):
        MandateAccountSnapshot(
            quote_currency="USDT",
            current_price=Decimal("60000"),
            market_data_at=NOW,
            available_quote_balance=Decimal("100"),
            current_position_notional=Decimal("10"),
            current_gross_exposure=Decimal("10"),
            daily_loss=Decimal("0"),
            orders_today=0,
            available_position_notional=Decimal("11"),
        )


def test_binance_fetch_spot_prices_uses_selected_testnet_and_exact_symbol_set():
    requests = []

    def transport(request, timeout):
        requests.append(request)
        parsed = urlparse(request.full_url)
        assert parsed.netloc == "testnet.binance.vision"
        assert parsed.path == "/api/v3/ticker/24hr"
        assert request.method == "GET"
        params = parse_qs(parsed.query)
        assert json.loads(params["symbols"][0]) == ["BTCUSDT", "BNBUSDT"]
        assert "x-mbx-apikey" not in {
            key.casefold() for key, _ in request.header_items()
        }
        return b'[{"symbol":"BTCUSDT","lastPrice":"60000.01","closeTime":1798459200000},{"symbol":"BNBUSDT","lastPrice":"501.25","closeTime":1798459200000}]'

    client = BinanceSpotClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=transport,
    )
    assert client.fetch_spot_prices(("BTCUSDT", "BNBUSDT", "BTCUSDT")) == {
        "BTCUSDT": Decimal("60000.01"),
        "BNBUSDT": Decimal("501.25"),
    }
    assert len(requests) == 1


@pytest.mark.parametrize(
    "response",
    [
        b'[{"symbol":"BTCUSDT","lastPrice":"60000","closeTime":1798459200000}]',
        b'[{"symbol":"BTCUSDT","lastPrice":"60000","closeTime":1798459200000},{"symbol":"BNBUSDT","lastPrice":"0","closeTime":1798459200000}]',
        b'[{"symbol":"BTCUSDT","lastPrice":"60000","closeTime":1798459200000},{"symbol":"BNBUSDT","lastPrice":"NaN","closeTime":1798459200000}]',
        b'[{"symbol":"BTCUSDT","lastPrice":"60000","closeTime":1798459200000},{"symbol":"ETHUSDT","lastPrice":"3000","closeTime":1798459200000}]',
    ],
)
def test_binance_fetch_spot_prices_rejects_missing_unrequested_or_invalid_marks(response):
    client = BinanceSpotClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: response,
    )
    with pytest.raises(BinanceReadOnlyError):
        client.fetch_spot_prices(("BTCUSDT", "BNBUSDT"))


def test_binance_fetch_spot_price_snapshot_carries_its_environment_and_retrieval_time():
    client = BinanceSpotClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: b'[{"symbol":"BTCUSDT","lastPrice":"60000","closeTime":1798459200000}]',
    )
    snapshot = client.fetch_spot_price_snapshot(("BTCUSDT",))

    assert isinstance(snapshot, BinanceSpotPriceSnapshot)
    assert snapshot.environment == "testnet"
    assert snapshot.retrieved_at == NOW
    assert snapshot.as_mapping() == {"BTCUSDT": Decimal("60000")}


def test_binance_fetch_spot_prices_rejects_invalid_symbol_sets():
    client = BinanceSpotClient(
        "testnet-key",
        "testnet-secret",
        environment="testnet",
        transport=lambda request, timeout: b"[]",
    )
    with pytest.raises(ValueError, match="between 1 and 100"):
        client.fetch_spot_prices(())
    with pytest.raises(ValueError, match="symbol"):
        client.fetch_spot_prices(("../BTCUSDT",))
