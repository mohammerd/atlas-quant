import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

import pytest

from atlas_quant.data.binance_history import fetch_binance_spot_history


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self):
        return self.payload


START = datetime(2026, 1, 1, tzinfo=UTC)


def row(day: int, close: str = "100"):
    timestamp = int((START + timedelta(days=day)).timestamp() * 1000)
    return [timestamp, "99", "101", "98", close, "2.5"]


def test_fetch_binance_history_paginates_and_is_chronological():
    first_page = [row(0), row(1)]
    second_page = [row(2), row(3)]
    calls = []

    def fake_urlopen(request, timeout):
        query = parse_qs(urlparse(request.full_url).query)
        calls.append(query)
        if len(calls) == 1:
            return FakeResponse(first_page)
        if len(calls) == 2:
            return FakeResponse(second_page)
        return FakeResponse([])

    with patch("atlas_quant.data.binance_history.urlopen", side_effect=fake_urlopen):
        bars = fetch_binance_spot_history(
            "BTCUSDT",
            start=START,
            end=START + timedelta(days=4),
            page_limit=2,
        )

    assert len(bars) == 4
    assert [bar.timestamp for bar in bars] == sorted(bar.timestamp for bar in bars)
    assert bars[0].instrument_id == "BTC/USDT"
    assert bars[-1].timestamp == START + timedelta(days=3)
    assert int(calls[1]["startTime"][0]) == int(row(1)[0]) + 1
    assert calls[0]["endTime"][0] == str(int((START + timedelta(days=4)).timestamp() * 1000) - 1)


def test_fetch_binance_history_uses_exclusive_end_boundary():
    with patch(
        "atlas_quant.data.binance_history.urlopen",
        return_value=FakeResponse([row(0), row(1)]),
    ):
        bars = fetch_binance_spot_history(
            "BTCUSDT",
            start=START,
            end=START + timedelta(days=1),
            page_limit=10,
        )

    assert [bar.timestamp for bar in bars] == [START]


def test_fetch_binance_history_rejects_conflicting_duplicate_candles():
    first_page = [row(0), row(1)]
    conflicting_page = [row(1, close="999"), row(2)]

    with patch(
        "atlas_quant.data.binance_history.urlopen",
        side_effect=[FakeResponse(first_page), FakeResponse(conflicting_page)],
    ):
        with pytest.raises(RuntimeError, match="not strictly chronological|Conflicting duplicate"):
            fetch_binance_spot_history(
                "BTCUSDT",
                start=START,
                end=START + timedelta(days=3),
                page_limit=2,
            )


def test_fetch_binance_history_rejects_bad_page_and_empty_ranges():
    with patch(
        "atlas_quant.data.binance_history.urlopen",
        return_value=FakeResponse({"code": -1121, "msg": "Invalid symbol"}),
    ):
        with pytest.raises(RuntimeError, match="Invalid symbol"):
            fetch_binance_spot_history(
                "BTCUSDT",
                start=START,
                end=START + timedelta(days=1),
            )

    with patch(
        "atlas_quant.data.binance_history.urlopen",
        return_value=FakeResponse([]),
    ):
        with pytest.raises(ValueError, match="no candles"):
            fetch_binance_spot_history(
                "BTCUSDT",
                start=START,
                end=START + timedelta(days=1),
            )


def test_fetch_binance_history_validates_range_and_timezone():
    with pytest.raises(ValueError, match="timezone-aware"):
        fetch_binance_spot_history(
            "BTCUSDT",
            start=datetime(2026, 1, 1),
            end=START + timedelta(days=1),
        )

    with pytest.raises(ValueError, match="later than start"):
        fetch_binance_spot_history(
            "BTCUSDT",
            start=START,
            end=START,
        )


def test_fetch_binance_history_rejects_unsafe_symbol_and_interval():
    with pytest.raises(ValueError, match="alphanumeric"):
        fetch_binance_spot_history(
            "../BTCUSDT",
            start=START,
            end=START + timedelta(days=1),
        )

    with pytest.raises(ValueError, match="unsupported Binance kline interval"):
        fetch_binance_spot_history(
            "BTCUSDT",
            interval="5w",
            start=START,
            end=START + timedelta(days=1),
        )
