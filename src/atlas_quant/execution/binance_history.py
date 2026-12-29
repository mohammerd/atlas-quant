"""Bounded, explicit per-symbol Binance Spot order and fill history coverage."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from atlas_quant.execution.binance_readonly import BinanceReadOnlyError, BinanceSpotClient


@dataclass(frozen=True, slots=True)
class _FeedCoverage:
    rows: tuple[dict[str, object], ...]
    complete: bool
    requests_made: int
    unresolved_windows: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class BinanceSpotActivityWindow:
    """One-symbol activity result; completeness applies only to this exact time window."""

    symbol: str
    start_time_ms: int
    end_time_ms: int
    orders: tuple[dict[str, object], ...]
    fills: tuple[dict[str, object], ...]
    orders_complete: bool
    fills_complete: bool
    order_requests: int
    fill_requests: int
    unresolved_order_windows: tuple[tuple[int, int], ...]
    unresolved_fill_windows: tuple[tuple[int, int], ...]

    @property
    def complete(self) -> bool:
        """True only when both symbol-scoped feeds cover the requested interval."""
        return self.orders_complete and self.fills_complete


def _validate_window(start_time_ms: int, end_time_ms: int) -> None:
    for name, value in (
        ("start_time_ms", start_time_ms),
        ("end_time_ms", end_time_ms),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if end_time_ms < start_time_ms:
        raise ValueError("end_time_ms must not be earlier than start_time_ms")
    if end_time_ms - start_time_ms > 24 * 60 * 60 * 1000:
        raise ValueError("history time window must not exceed 24 hours")


def _numeric_identifier(row: dict[str, object], field: str) -> int:
    value = row.get(field)
    if isinstance(value, bool):
        raise BinanceReadOnlyError("Binance history returned an invalid event identifier")
    try:
        identifier = int(value)
    except (TypeError, ValueError, OverflowError):
        raise BinanceReadOnlyError("Binance history returned an invalid event identifier") from None
    if identifier < 0 or str(identifier) != str(value):
        raise BinanceReadOnlyError("Binance history returned an invalid event identifier")
    return identifier


def _event_timestamp(row: dict[str, object], *, start_time_ms: int, end_time_ms: int) -> int:
    value = row.get("time")
    if isinstance(value, bool) or not isinstance(value, int):
        raise BinanceReadOnlyError("Binance history returned an invalid event timestamp")
    if not start_time_ms <= value <= end_time_ms:
        raise BinanceReadOnlyError("Binance history returned an event outside the requested window")
    return value


def _fetch_feed(
    fetch_page: Callable[[str, int, int, int], list[dict[str, object]]],
    *,
    symbol: str,
    start_time_ms: int,
    end_time_ms: int,
    limit: int,
    max_requests: int,
    identifier_field: str,
) -> _FeedCoverage:
    pending = [(start_time_ms, end_time_ms)]
    unresolved: list[tuple[int, int]] = []
    records: dict[int, dict[str, object]] = {}
    requests_made = 0

    while pending:
        if requests_made >= max_requests:
            unresolved.extend(pending)
            break

        window_start, window_end = pending.pop()
        page = fetch_page(symbol, window_start, window_end, limit)
        requests_made += 1

        for row in page:
            if row.get("symbol") != symbol:
                raise BinanceReadOnlyError("Binance history returned an unexpected symbol")
            identifier = _numeric_identifier(row, identifier_field)
            _event_timestamp(
                row,
                start_time_ms=window_start,
                end_time_ms=window_end,
            )
            previous = records.get(identifier)
            if previous is not None and previous != row:
                raise BinanceReadOnlyError("Binance history repeated an event with conflicting data")
            records[identifier] = row

        if len(page) < limit:
            continue

        if window_start == window_end:
            # A saturated 1 ms bucket cannot be proven complete from a capped page.
            unresolved.append((window_start, window_end))
            continue

        midpoint = (window_start + window_end) // 2
        # Millisecond windows are inclusive. +1 prevents a boundary gap or overlap.
        pending.append((midpoint + 1, window_end))
        pending.append((window_start, midpoint))

    ordered = tuple(
        row
        for _, row in sorted(
            records.items(),
            key=lambda item: (
                int(item[1]["time"]),
                item[0],
            ),
        )
    )
    return _FeedCoverage(
        rows=ordered,
        complete=not unresolved,
        requests_made=requests_made,
        unresolved_windows=tuple(sorted(unresolved)),
    )


def fetch_binance_spot_activity_window(
    client: BinanceSpotClient,
    *,
    symbol: str,
    start_time_ms: int,
    end_time_ms: int,
    limit: int = 1000,
    max_requests_per_feed: int = 16,
) -> BinanceSpotActivityWindow:
    """Fetch one symbol's orders and fills without claiming account-wide completeness.

    A page that reaches the provider limit is split into disjoint millisecond windows.
    If the request budget is exhausted, or a one-millisecond bucket remains saturated,
    the affected feed is returned as incomplete with its unresolved windows preserved.
    """
    normalized_symbol = symbol.upper() if isinstance(symbol, str) else ""
    _validate_window(start_time_ms, end_time_ms)

    if not normalized_symbol or not normalized_symbol.isalnum() or len(normalized_symbol) > 32:
        raise ValueError("symbol must be 2-32 alphanumeric characters")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be an integer between 1 and 1000")
    if (
        isinstance(max_requests_per_feed, bool)
        or not isinstance(max_requests_per_feed, int)
        or not 1 <= max_requests_per_feed <= 128
    ):
        raise ValueError("max_requests_per_feed must be between 1 and 128")

    orders = _fetch_feed(
        lambda ticker, start, end, page_limit: client.fetch_all_orders(
            ticker,
            start_time_ms=start,
            end_time_ms=end,
            limit=page_limit,
        ),
        symbol=normalized_symbol,
        start_time_ms=start_time_ms,
        end_time_ms=end_time_ms,
        limit=limit,
        max_requests=max_requests_per_feed,
        identifier_field="orderId",
    )
    fills = _fetch_feed(
        lambda ticker, start, end, page_limit: client.fetch_my_trades(
            ticker,
            start_time_ms=start,
            end_time_ms=end,
            limit=page_limit,
        ),
        symbol=normalized_symbol,
        start_time_ms=start_time_ms,
        end_time_ms=end_time_ms,
        limit=limit,
        max_requests=max_requests_per_feed,
        identifier_field="id",
    )

    return BinanceSpotActivityWindow(
        symbol=normalized_symbol,
        start_time_ms=start_time_ms,
        end_time_ms=end_time_ms,
        orders=orders.rows,
        fills=fills.rows,
        orders_complete=orders.complete,
        fills_complete=fills.complete,
        order_requests=orders.requests_made,
        fill_requests=fills.requests_made,
        unresolved_order_windows=orders.unresolved_windows,
        unresolved_fill_windows=fills.unresolved_windows,
    )
