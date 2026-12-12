"""Read-only Binance public spot klines; no private or order API."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from atlas_quant.models import AssetClass, MarketBar, VolumeType

BASE_URL = "https://data-api.binance.vision/api/v3/klines"

def fetch_binance_spot_bars(
    symbol: str, *, quote_asset: str = "USDT", interval: str = "1d",
    limit: int = 100, timeout: float = 20.0,
) -> list[MarketBar]:
    ticker, quote = symbol.strip().upper(), quote_asset.strip().upper()
    if not ticker or not quote or len(ticker) <= len(quote) or not ticker.endswith(quote):
        raise ValueError("symbol must end with quote_asset")
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    if not interval.strip():
        raise ValueError("interval must not be empty")
    params = urlencode({"symbol": ticker, "interval": interval, "limit": limit})
    request = Request(f"{BASE_URL}?{params}", headers={"User-Agent": "atlas-quant/0.1.0"})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Binance public data request failed: {exc}") from exc
    if isinstance(payload, dict):
        raise RuntimeError(f"Binance API error: {payload.get('msg', 'unexpected response')}")
    if not isinstance(payload, list):
        raise RuntimeError("Unexpected Binance kline payload")
    base = ticker[:-len(quote)]
    bars = []
    for row in payload:
        if not isinstance(row, list) or len(row) < 6:
            raise RuntimeError("Malformed Binance kline row")
        bars.append(MarketBar(
            instrument_id=f"{base}/{quote}", asset_class=AssetClass.CRYPTO,
            venue="BINANCE_SPOT", timestamp=datetime.fromtimestamp(int(row[0]) / 1000, tz=timezone.utc),
            timeframe=interval, open=Decimal(str(row[1])), high=Decimal(str(row[2])),
            low=Decimal(str(row[3])), close=Decimal(str(row[4])), volume=Decimal(str(row[5])),
            volume_unit=base, currency=quote, volume_type=VolumeType.TRADED,
            source="binance_spot_public_api", adjustment="unadjusted",
        ))
    return bars
