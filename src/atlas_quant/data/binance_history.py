"""Paginated, read-only Binance Spot historical kline retrieval.

The returned candles are venue-specific market observations. This module does
not authenticate data rights, create live account access, or submit orders.
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from atlas_quant.models import AssetClass, MarketBar, VolumeType

BASE_URL = "https://data-api.binance.vision/api/v3/klines"
_SYMBOL_PATTERN = re.compile(r"^[A-Z0-9]{2,32}$")
_SUPPORTED_INTERVALS = frozenset({
    "1s", "1m", "3m", "5m", "15m", "30m",
    "1h", "2h", "4h", "6h", "8h", "12h",
    "1d", "3d", "1w", "1M",
})


def _milliseconds(value: datetime, field_name: str) -> int:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime")
    normalized = value.astimezone(UTC)
    return int(normalized.timestamp() * 1000)


def _decimal(value: object, field_name: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise RuntimeError(f"Binance kline {field_name} is not a decimal") from exc
    if not parsed.is_finite():
        raise RuntimeError(f"Binance kline {field_name} must be finite")
    return parsed


def fetch_binance_spot_history(
    symbol: str,
    *,
    quote_asset: str = "USDT",
    interval: str = "1d",
    start: datetime,
    end: datetime,
    timeout: float = 20.0,
    page_limit: int = 1000,
    max_pages: int = 10_000,
) -> list[MarketBar]:
    """Fetch candles in [start, end), paging forward by each candle open time.

    Binance limits each kline request to at most 1,000 rows. The explicit
    page_limit is primarily useful for deterministic tests; production callers
    should keep the default. end is exclusive and timestamps are normalized
    to UTC. Conflicting duplicate candles fail closed.
    """
    ticker = symbol.strip().upper()
    quote = quote_asset.strip().upper()
    if (
        not _SYMBOL_PATTERN.fullmatch(ticker)
        or not _SYMBOL_PATTERN.fullmatch(quote)
        or len(ticker) <= len(quote)
        or not ticker.endswith(quote)
    ):
        raise ValueError("symbol and quote_asset must be alphanumeric; symbol must end with quote_asset")
    if interval not in _SUPPORTED_INTERVALS:
        raise ValueError(f"unsupported Binance kline interval: {interval}")
    if not 1 <= page_limit <= 1000:
        raise ValueError("page_limit must be between 1 and 1000")
    if not 1 <= max_pages <= 100_000:
        raise ValueError("max_pages must be between 1 and 100000")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    start_ms = _milliseconds(start, "start")
    end_ms = _milliseconds(end, "end")
    if start_ms >= end_ms:
        raise ValueError("end must be later than start")

    base_asset = ticker[:-len(quote)]
    next_start_ms = start_ms
    previous_open_ms: int | None = None
    seen: dict[int, tuple[object, ...]] = {}
    bars: list[MarketBar] = []

    for _page_number in range(max_pages):
        params = urlencode({
            "symbol": ticker,
            "interval": interval,
            "startTime": next_start_ms,
            "endTime": end_ms - 1,
            "limit": page_limit,
        })
        request = Request(
            f"{BASE_URL}?{params}",
            headers={"User-Agent": "atlas-quant/0.1.0"},
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Binance historical data request failed: {exc}") from exc

        if isinstance(payload, dict):
            raise RuntimeError(f"Binance API error: {payload.get('msg', 'unexpected response')}")
        if not isinstance(payload, list):
            raise RuntimeError("Unexpected Binance historical kline payload")
        if not payload:
            break

        page_last_open_ms: int | None = None
        for row in payload:
            if not isinstance(row, list) or len(row) < 6:
                raise RuntimeError("Malformed Binance historical kline row")
            try:
                open_ms = int(row[0])
            except (TypeError, ValueError) as exc:
                raise RuntimeError("Binance kline open time must be an integer") from exc

            if page_last_open_ms is not None and open_ms <= page_last_open_ms:
                raise RuntimeError("Binance kline page is not strictly chronological")
            page_last_open_ms = open_ms

            if open_ms < start_ms or open_ms >= end_ms:
                continue
            values = tuple(row[:6])
            previous = seen.get(open_ms)
            if previous is not None:
                if previous != values:
                    raise RuntimeError("Conflicting duplicate Binance candle across pages")
                continue
            if previous_open_ms is not None and open_ms <= previous_open_ms:
                raise RuntimeError("Binance pagination did not advance chronologically")

            seen[open_ms] = values
            previous_open_ms = open_ms
            bars.append(MarketBar(
                instrument_id=f"{base_asset}/{quote}",
                asset_class=AssetClass.CRYPTO,
                venue="BINANCE_SPOT",
                timestamp=datetime.fromtimestamp(open_ms / 1000, tz=UTC),
                timeframe=interval,
                open=_decimal(row[1], "open"),
                high=_decimal(row[2], "high"),
                low=_decimal(row[3], "low"),
                close=_decimal(row[4], "close"),
                volume=_decimal(row[5], "volume"),
                volume_unit=base_asset,
                currency=quote,
                volume_type=VolumeType.TRADED,
                source="binance_spot_public_api",
                adjustment="unadjusted",
            ))

        if page_last_open_ms is None or page_last_open_ms < next_start_ms:
            raise RuntimeError("Binance pagination returned a page without forward progress")
        next_value = page_last_open_ms + 1
        if next_value <= next_start_ms:
            raise RuntimeError("Binance pagination failed to advance")
        next_start_ms = next_value

        if len(payload) < page_limit or page_last_open_ms >= end_ms - 1:
            break
    else:
        raise RuntimeError(
            f"Binance history exceeded max_pages={max_pages}; narrow the date range "
            "or use a coarser interval"
        )

    if not bars:
        raise ValueError("Binance returned no candles inside the requested date range")
    return bars
