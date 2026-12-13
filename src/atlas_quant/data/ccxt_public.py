"""Read-only spot OHLCV ingestion through the optional CCXT dependency.

This adapter deliberately uses only public market metadata and OHLCV methods.
It never accepts credentials or invokes private account/order endpoints.
"""
from __future__ import annotations

import importlib
from contextlib import suppress
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from math import isfinite
from typing import Any

from atlas_quant.models import AssetClass, MarketBar, VolumeType


def _decimal(value: Any, field_name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"CCXT returned an invalid {field_name} value") from exc
    if not result.is_finite():
        raise ValueError(f"CCXT returned a non-finite {field_name} value")
    return result


def fetch_ccxt_spot_bars(
    exchange_id: str,
    symbol: str,
    *,
    timeframe: str = "1d",
    limit: int = 100,
    timeout: float = 20.0,
) -> list[MarketBar]:
    """Fetch canonical OHLCV bars from a CCXT exchange's public spot API."""
    normalized_exchange = exchange_id.strip().lower()
    normalized_symbol = symbol.strip()
    normalized_timeframe = timeframe.strip()

    if not normalized_exchange:
        raise ValueError("exchange_id must not be empty")
    if not normalized_symbol:
        raise ValueError("symbol must not be empty")
    if not normalized_timeframe:
        raise ValueError("timeframe must not be empty")
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    if not isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a finite positive number")

    try:
        ccxt_module = importlib.import_module("ccxt")
    except ImportError as exc:
        raise RuntimeError(
            "CCXT is optional; install it with: python -m pip install -e '.[crypto]'"
        ) from exc

    supported_exchanges = getattr(ccxt_module, "exchanges", ())
    if normalized_exchange not in supported_exchanges:
        raise ValueError(f"unsupported CCXT exchange: {normalized_exchange}")

    exchange_class = getattr(ccxt_module, normalized_exchange, None)
    if not callable(exchange_class):
        raise ValueError(f"CCXT exchange constructor is unavailable: {normalized_exchange}")

    # No API key, secret, password, wallet or private-account configuration is accepted.
    try:
        exchange = exchange_class({
            "enableRateLimit": True,
            "timeout": int(timeout * 1000),
        })
    except Exception as exc:
        raise RuntimeError(
            f"could not initialize CCXT exchange {normalized_exchange}: {exc}"
        ) from exc

    try:
        try:
            exchange.load_markets()
        except Exception as exc:
            raise RuntimeError(
                f"could not load public markets from {normalized_exchange}: {exc}"
            ) from exc

        capabilities = getattr(exchange, "has", {})
        if not isinstance(capabilities, dict) or capabilities.get("fetchOHLCV") is not True:
            raise ValueError(
                f"{normalized_exchange} does not expose native public OHLCV support"
            )

        timeframes = getattr(exchange, "timeframes", {})
        if not isinstance(timeframes, dict) or normalized_timeframe not in timeframes:
            raise ValueError(
                f"timeframe {normalized_timeframe!r} is not supported by {normalized_exchange}"
            )

        markets = getattr(exchange, "markets", {})
        market = markets.get(normalized_symbol) if isinstance(markets, dict) else None
        if not isinstance(market, dict):
            raise ValueError(
                f"spot market {normalized_symbol!r} was not found on {normalized_exchange}"
            )
        if market.get("spot") is not True:
            raise ValueError("Atlas CCXT ingestion accepts spot markets only")

        base = str(market.get("base") or "").strip()
        quote = str(market.get("quote") or "").strip()
        if not base or not quote:
            raise ValueError("CCXT market metadata is missing base or quote currency")

        try:
            candles = exchange.fetch_ohlcv(
                normalized_symbol,
                normalized_timeframe,
                None,
                limit,
            )
        except Exception as exc:
            raise RuntimeError(
                f"public OHLCV request failed for {normalized_exchange} "
                f"{normalized_symbol}: {exc}"
            ) from exc

        if not isinstance(candles, list):
            raise RuntimeError("CCXT returned an unexpected OHLCV response")

        bars: list[MarketBar] = []
        for row in candles:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                raise ValueError("CCXT returned a malformed OHLCV candle")
            try:
                timestamp_ms = int(row[0])
                timestamp = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
            except (OverflowError, OSError, TypeError, ValueError) as exc:
                raise ValueError("CCXT returned an invalid candle timestamp") from exc
            if timestamp_ms < 0:
                raise ValueError("CCXT returned a negative candle timestamp")

            open_price = _decimal(row[1], "open")
            high_price = _decimal(row[2], "high")
            low_price = _decimal(row[3], "low")
            close_price = _decimal(row[4], "close")
            volume = _decimal(row[5], "volume")
            if min(open_price, high_price, low_price, close_price) <= 0:
                raise ValueError("CCXT returned a non-positive OHLC price")
            if volume < 0:
                raise ValueError("CCXT returned negative traded volume")

            bars.append(MarketBar(
                instrument_id=f"{base}/{quote}",
                asset_class=AssetClass.CRYPTO,
                venue=f"{normalized_exchange.upper()}_SPOT",
                timestamp=timestamp,
                timeframe=normalized_timeframe,
                open=open_price,
                high=high_price,
                low=low_price,
                close=close_price,
                volume=volume,
                volume_unit=base,
                currency=quote,
                volume_type=VolumeType.TRADED,
                source=f"ccxt_{normalized_exchange}_public_api",
                adjustment="unadjusted",
            ))
        return bars
    finally:
        close = getattr(exchange, "close", None)
        if callable(close):
            with suppress(Exception):
                close()
