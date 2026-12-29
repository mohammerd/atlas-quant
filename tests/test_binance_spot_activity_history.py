from __future__ import annotations

from collections.abc import Callable

import pytest

from atlas_quant.execution.binance_history import fetch_binance_spot_activity_window
from atlas_quant.execution.binance_readonly import BinanceReadOnlyError


def order(order_id: int, timestamp: int, *, symbol: str = "BTCUSDT") -> dict[str, object]:
    return {"symbol": symbol, "orderId": order_id, "time": timestamp, "status": "FILLED"}


def fill(fill_id: int, timestamp: int, *, symbol: str = "BTCUSDT") -> dict[str, object]:
    return {"symbol": symbol, "id": fill_id, "time": timestamp, "qty": "0.1"}


class FakeBinanceClient:
    def __init__(
        self,
        *,
        orders: Callable[[str, int, int, int], list[dict[str, object]]],
        fills: Callable[[str, int, int, int], list[dict[str, object]]],
    ) -> None:
        self.orders = orders
        self.fills = fills
        self.order_calls: list[tuple[str, int, int, int]] = []
        self.fill_calls: list[tuple[str, int, int, int]] = []

    def fetch_all_orders(
        self, symbol: str, *, start_time_ms: int, end_time_ms: int, limit: int
    ) -> list[dict[str, object]]:
        request = (symbol, start_time_ms, end_time_ms, limit)
        self.order_calls.append(request)
        return self.orders(*request)

    def fetch_my_trades(
        self, symbol: str, *, start_time_ms: int, end_time_ms: int, limit: int
    ) -> list[dict[str, object]]:
        request = (symbol, start_time_ms, end_time_ms, limit)
        self.fill_calls.append(request)
        return self.fills(*request)


def test_activity_window_reports_complete_feeds_and_stably_sorts_events() -> None:
    client = FakeBinanceClient(
        orders=lambda *_: [order(2, 20), order(1, 10)],
        fills=lambda *_: [fill(8, 20), fill(7, 10)],
    )

    result = fetch_binance_spot_activity_window(
        client, symbol="btcusdt", start_time_ms=0, end_time_ms=100, limit=10
    )

    assert result.symbol == "BTCUSDT"
    assert result.complete is True
    assert result.orders_complete is True
    assert result.fills_complete is True
    assert [row["orderId"] for row in result.orders] == [1, 2]
    assert [row["id"] for row in result.fills] == [7, 8]
    assert result.order_requests == result.fill_requests == 1
    assert client.order_calls == [("BTCUSDT", 0, 100, 10)]
    assert client.fill_calls == [("BTCUSDT", 0, 100, 10)]


def test_saturated_page_is_split_into_disjoint_windows_and_deduplicated() -> None:
    calls: list[tuple[int, int]] = []

    def orders(symbol: str, start: int, end: int, limit: int) -> list[dict[str, object]]:
        calls.append((start, end))
        if (start, end) == (0, 10):
            return [order(1, 0), order(2, 10)]
        if (start, end) == (0, 5):
            return [order(1, 0)]
        if (start, end) == (6, 10):
            return [order(2, 10)]
        raise AssertionError(f"unexpected order window: {(start, end)}")

    client = FakeBinanceClient(orders=orders, fills=lambda *_: [])
    result = fetch_binance_spot_activity_window(
        client, symbol="BTCUSDT", start_time_ms=0, end_time_ms=10, limit=2
    )

    assert calls == [(0, 10), (0, 5), (6, 10)]
    assert result.orders_complete is True
    assert result.fills_complete is True
    assert result.complete is True
    assert result.order_requests == 3
    assert [row["orderId"] for row in result.orders] == [1, 2]


def test_request_budget_exhaustion_preserves_unresolved_windows() -> None:
    client = FakeBinanceClient(
        orders=lambda *_: [order(1, 1), order(2, 2)],
        fills=lambda *_: [fill(1, 1)],
    )

    result = fetch_binance_spot_activity_window(
        client,
        symbol="BTCUSDT",
        start_time_ms=0,
        end_time_ms=10,
        limit=2,
        max_requests_per_feed=1,
    )

    assert result.orders_complete is False
    assert result.fills_complete is True
    assert result.complete is False
    assert result.unresolved_order_windows == ((0, 5), (6, 10))
    assert result.unresolved_fill_windows == ()
    assert result.order_requests == result.fill_requests == 1


def test_saturated_single_millisecond_bucket_is_incomplete() -> None:
    client = FakeBinanceClient(
        orders=lambda *_: [order(1, 5)],
        fills=lambda *_: [],
    )

    result = fetch_binance_spot_activity_window(
        client, symbol="BTCUSDT", start_time_ms=5, end_time_ms=5, limit=1
    )

    assert result.orders_complete is False
    assert result.unresolved_order_windows == ((5, 5),)
    assert result.complete is False


@pytest.mark.parametrize(
    ("orders", "message"),
    [
        (lambda *_: [order(1, 1, symbol="ETHUSDT")], "unexpected symbol"),
        (lambda *_: [{"symbol": "BTCUSDT", "orderId": True, "time": 1}], "event identifier"),
        (lambda *_: [order(1, -1)], "outside the requested window"),
        (lambda *_: [{"symbol": "BTCUSDT", "orderId": 1, "time": "1"}], "event timestamp"),
    ],
)
def test_invalid_provider_history_fails_closed(
    orders: Callable[[str, int, int, int], list[dict[str, object]]],
    message: str,
) -> None:
    client = FakeBinanceClient(orders=orders, fills=lambda *_: [])

    with pytest.raises(BinanceReadOnlyError, match=message):
        fetch_binance_spot_activity_window(
            client, symbol="BTCUSDT", start_time_ms=0, end_time_ms=10, limit=10
        )


def test_conflicting_duplicate_event_fails_closed() -> None:
    def orders(_symbol: str, start: int, end: int, _limit: int) -> list[dict[str, object]]:
        if (start, end) == (0, 2):
            return [order(1, 1), order(2, 2)]
        if (start, end) == (0, 1):
            return [order(1, 1) | {"status": "CANCELED"}]
        return [order(2, 2)]

    client = FakeBinanceClient(orders=orders, fills=lambda *_: [])

    with pytest.raises(BinanceReadOnlyError, match="conflicting data"):
        fetch_binance_spot_activity_window(
            client, symbol="BTCUSDT", start_time_ms=0, end_time_ms=2, limit=2
        )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"start_time_ms": -1, "end_time_ms": 1}, "start_time_ms"),
        ({"start_time_ms": 2, "end_time_ms": 1}, "earlier"),
        ({"start_time_ms": 0, "end_time_ms": 86_400_001}, "24 hours"),
        ({"start_time_ms": True, "end_time_ms": 1}, "start_time_ms"),
    ],
)
def test_activity_window_rejects_invalid_time_ranges(kwargs: dict[str, object], message: str) -> None:
    client = FakeBinanceClient(orders=lambda *_: [], fills=lambda *_: [])

    with pytest.raises(ValueError, match=message):
        fetch_binance_spot_activity_window(client, symbol="BTCUSDT", **kwargs)


def test_activity_window_rejects_invalid_symbol_and_limits() -> None:
    client = FakeBinanceClient(orders=lambda *_: [], fills=lambda *_: [])

    with pytest.raises(ValueError, match="symbol"):
        fetch_binance_spot_activity_window(
            client, symbol="../", start_time_ms=0, end_time_ms=1
        )
    with pytest.raises(ValueError, match="limit"):
        fetch_binance_spot_activity_window(
            client, symbol="BTCUSDT", start_time_ms=0, end_time_ms=1, limit=1001
        )
    with pytest.raises(ValueError, match="max_requests_per_feed"):
        fetch_binance_spot_activity_window(
            client,
            symbol="BTCUSDT",
            start_time_ms=0,
            end_time_ms=1,
            max_requests_per_feed=129,
        )
    assert client.order_calls == client.fill_calls == []
