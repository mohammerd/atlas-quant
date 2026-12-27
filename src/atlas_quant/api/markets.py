"""Public spot-market data endpoints for the Atlas live market terminal.

These routes only call exchange public market-data endpoints. They never accept
exchange credentials and never access private account or order APIs.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Mapping, Sequence
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

router = APIRouter(prefix="/api/v1/markets", tags=["markets"])

_EXCHANGES = Literal["binance", "bitget"]
_INTERVALS = Literal["1m", "5m", "15m", "30m", "1h", "4h", "6h", "12h", "1d"]
_SYMBOL_PATTERN = re.compile(r"^[A-Z0-9]{5,20}$")
_INTERVAL_SECONDS = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "6h": 21600,
    "12h": 43200,
    "1d": 86400,
}


class MarketCandle(BaseModel):
    """A normalized spot OHLCV candle; time is Unix seconds in UTC."""

    time: int
    open: float
    high: float
    low: float
    close: float
    base_volume: float
    quote_volume: float | None = None
    closed: bool


class MarketCandlesResponse(BaseModel):
    exchange: str
    symbol: str
    interval: str
    source: str
    retrieved_at: int
    candles: list[MarketCandle]


class MarketTicker(BaseModel):
    symbol: str
    last_price: float
    change_24h_percent: float
    high_24h: float
    low_24h: float
    base_volume_24h: float
    quote_volume_24h: float | None = None


class MarketTickersResponse(BaseModel):
    exchange: str
    source: str
    retrieved_at: int
    tickers: list[MarketTicker]


def _read_json(url: str, *, timeout: float = 8.0) -> object:
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "AtlasQuant/0.1.0 market-data",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Exchange public market-data request failed") from exc


def _number(value: object, field: str) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"Exchange returned an invalid {field}") from None
    if not math.isfinite(number):
        raise ValueError(f"Exchange returned a non-finite {field}")
    return number


def _validate_symbol(symbol: str) -> str:
    normalized = symbol.strip().upper()
    if not _SYMBOL_PATTERN.fullmatch(normalized):
        raise HTTPException(status_code=422, detail="symbol must be an uppercase spot pair such as BTCUSDT")
    return normalized


def _fetch_candle_payload(exchange: str, symbol: str, interval: str, limit: int) -> object:
    if exchange == "binance":
        query = urlencode({"symbol": symbol, "interval": interval, "limit": limit})
        return _read_json(f"https://data-api.binance.vision/api/v3/klines?{query}")

    query = urlencode({
        "category": "SPOT",
        "symbol": symbol,
        "interval": interval.upper() if interval.endswith("h") or interval.endswith("d") else interval,
        "type": "market",
        "limit": limit,
    })
    return _read_json(f"https://api.bitget.com/api/v3/market/candles?{query}")


def _normalize_candles(
    exchange: str,
    symbol: str,
    interval: str,
    payload: object,
    retrieved_at: int,
) -> list[MarketCandle]:
    if exchange == "bitget":
        if not isinstance(payload, Mapping) or payload.get("code") != "00000":
            raise ValueError("Bitget returned an unsuccessful candle response")
        rows = payload.get("data")
    else:
        rows = payload

    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise ValueError("Exchange returned an invalid candle collection")

    interval_ms = _INTERVAL_SECONDS[interval] * 1000
    candles: list[MarketCandle] = []
    for row in rows:
        if not isinstance(row, Sequence) or isinstance(row, (str, bytes)) or len(row) < 6:
            raise ValueError("Exchange returned a malformed candle")

        timestamp_ms = int(str(row[0]))
        open_price = _number(row[1], "open price")
        high_price = _number(row[2], "high price")
        low_price = _number(row[3], "low price")
        close_price = _number(row[4], "close price")
        base_volume = _number(row[5], "base volume")
        quote_volume_index = 7 if exchange == "binance" else 6
        quote_volume = (
            _number(row[quote_volume_index], "quote volume")
            if len(row) > quote_volume_index else None
        )

        if timestamp_ms <= 0 or min(open_price, high_price, low_price, close_price) <= 0 or base_volume < 0:
            raise ValueError("Exchange returned invalid OHLCV values")
        if high_price < max(open_price, close_price, low_price) or low_price > min(open_price, close_price, high_price):
            raise ValueError("Exchange returned inconsistent OHLC prices")

        candles.append(MarketCandle(
            time=timestamp_ms // 1000,
            open=open_price,
            high=high_price,
            low=low_price,
            close=close_price,
            base_volume=base_volume,
            quote_volume=quote_volume,
            closed=timestamp_ms + interval_ms <= retrieved_at,
        ))

    candles.sort(key=lambda candle: candle.time)
    deduplicated: dict[int, MarketCandle] = {candle.time: candle for candle in candles}
    return list(deduplicated.values())


@router.get("/candles", response_model=MarketCandlesResponse)
def read_market_candles(
    exchange: _EXCHANGES = "binance",
    symbol: str = Query(default="BTCUSDT", min_length=5, max_length=20),
    interval: _INTERVALS = "1m",
    limit: int = Query(default=500, ge=50, le=1000),
) -> MarketCandlesResponse:
    """Return real public spot candles from Binance or Bitget."""
    normalized_symbol = _validate_symbol(symbol)
    retrieved_at = int(time.time() * 1000)
    try:
        payload = _fetch_candle_payload(exchange, normalized_symbol, interval, limit)
        candles = _normalize_candles(exchange, normalized_symbol, interval, payload, retrieved_at)
    except (RuntimeError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return MarketCandlesResponse(
        exchange=exchange,
        symbol=normalized_symbol,
        interval=interval,
        source=f"{exchange}_spot_public_api",
        retrieved_at=retrieved_at,
        candles=candles,
    )


def _fetch_tickers_payload(exchange: str, symbols: list[str]) -> object:
    if exchange == "binance":
        query = urlencode({"symbols": json.dumps(symbols, separators=(",", ":"))})
        return _read_json(f"https://data-api.binance.vision/api/v3/ticker/24hr?{query}")

    query = urlencode({"category": "SPOT"})
    payload = _read_json(f"https://api.bitget.com/api/v3/market/tickers?{query}")
    if not isinstance(payload, Mapping) or payload.get("code") != "00000":
        raise ValueError("Bitget returned an unsuccessful ticker response")
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise ValueError("Bitget returned an invalid ticker collection")
    wanted = set(symbols)
    return [row for row in rows if isinstance(row, Mapping) and row.get("symbol") in wanted]


def _normalize_tickers(exchange: str, symbols: list[str], payload: object) -> list[MarketTicker]:
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        raise ValueError("Exchange returned an invalid ticker collection")

    normalized: dict[str, MarketTicker] = {}
    for row in payload:
        if not isinstance(row, Mapping):
            raise ValueError("Exchange returned a malformed ticker")
        symbol = str(row.get("symbol", "")).upper()
        if symbol not in symbols:
            continue
        if exchange == "binance":
            last = _number(row.get("lastPrice"), "last price")
            change = _number(row.get("priceChangePercent"), "24-hour percentage change")
            high = _number(row.get("highPrice"), "24-hour high")
            low = _number(row.get("lowPrice"), "24-hour low")
            base_volume = _number(row.get("volume"), "24-hour base volume")
            quote_volume = _number(row.get("quoteVolume"), "24-hour quote volume")
        else:
            last = _number(row.get("lastPrice"), "last price")
            change = _number(row.get("price24hPcnt"), "24-hour percentage change") * 100
            high = _number(row.get("highPrice24h"), "24-hour high")
            low = _number(row.get("lowPrice24h"), "24-hour low")
            base_volume = _number(row.get("volume24h"), "24-hour base volume")
            quote_volume = _number(row.get("turnover24h"), "24-hour quote volume")

        if min(last, high, low) <= 0 or base_volume < 0:
            raise ValueError("Exchange returned invalid ticker values")
        normalized[symbol] = MarketTicker(
            symbol=symbol,
            last_price=last,
            change_24h_percent=change,
            high_24h=high,
            low_24h=low,
            base_volume_24h=base_volume,
            quote_volume_24h=quote_volume,
        )

    return [normalized[symbol] for symbol in symbols if symbol in normalized]


@router.get("/tickers", response_model=MarketTickersResponse)
def read_market_tickers(
    exchange: _EXCHANGES = "binance",
    symbols: str = Query(
        default="BTCUSDT,ETHUSDT,BNBUSDT,SOLUSDT,XRPUSDT,ADAUSDT,DOGEUSDT",
        min_length=5,
        max_length=500,
    ),
) -> MarketTickersResponse:
    """Return real 24-hour public spot ticker data for selected pairs."""
    requested = [_validate_symbol(item) for item in symbols.split(",") if item.strip()]
    requested = list(dict.fromkeys(requested))
    if not requested or len(requested) > 20:
        raise HTTPException(status_code=422, detail="request between 1 and 20 spot symbols")

    retrieved_at = int(time.time() * 1000)
    try:
        payload = _fetch_tickers_payload(exchange, requested)
        tickers = _normalize_tickers(exchange, requested, payload)
    except (RuntimeError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return MarketTickersResponse(
        exchange=exchange,
        source=f"{exchange}_spot_public_api",
        retrieved_at=retrieved_at,
        tickers=tickers,
    )
