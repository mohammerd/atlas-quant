"""Alpha Vantage read-only daily equity and FX CSV adapters."""
from __future__ import annotations
import csv
import io
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from atlas_quant.models import AssetClass, MarketBar, VolumeType

BASE_URL = "https://www.alphavantage.co/query"

def _download_csv(params: dict[str, str], api_key: str, timeout: float) -> list[dict[str, str]]:
    if not api_key.strip():
        raise ValueError("Alpha Vantage API key is required; set ALPHAVANTAGE_API_KEY")
    query = urlencode({**params, "apikey": api_key, "datatype": "csv"})
    request = Request(f"{BASE_URL}?{query}", headers={"User-Agent": "atlas-quant/0.1.0"})
    try:
        with urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"Alpha Vantage request failed: {exc}") from exc
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "timestamp" not in reader.fieldnames:
        excerpt = text.strip().replace("\n", " ")[:240]
        raise RuntimeError(f"Alpha Vantage returned non-CSV data: {excerpt}")
    return list(reader)

def _date_label(value: str) -> datetime:
    return datetime.strptime(value.strip(), "%Y-%m-%d").replace(tzinfo=UTC)


def _chronological_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Normalize provider row order before constructing the canonical time series."""
    try:
        return sorted(rows, key=lambda row: _date_label(row["timestamp"]))
    except (KeyError, ValueError) as exc:
        raise RuntimeError("Alpha Vantage returned malformed daily CSV data") from exc

def fetch_alpha_vantage_equity_daily(
    symbol: str, *, currency: str, api_key: str, outputsize: str = "compact",
    timeout: float = 20.0,
) -> list[MarketBar]:
    ticker, quote = symbol.strip().upper(), currency.strip().upper()
    if not ticker or not quote:
        raise ValueError("symbol and currency are required")
    if outputsize not in {"compact", "full"}:
        raise ValueError("outputsize must be compact or full")
    rows = _download_csv(
        {"function": "TIME_SERIES_DAILY", "symbol": ticker, "outputsize": outputsize},
        api_key, timeout,
    )
    return [MarketBar(
        instrument_id=ticker, asset_class=AssetClass.EQUITY, venue="ALPHAVANTAGE_DATA",
        timestamp=_date_label(row["timestamp"]), timeframe="1d",
        open=Decimal(row["open"]), high=Decimal(row["high"]), low=Decimal(row["low"]),
        close=Decimal(row["close"]), volume=Decimal(row["volume"]), volume_unit="shares",
        currency=quote, volume_type=VolumeType.TRADED, source="alpha_vantage_time_series_daily",
        adjustment="unadjusted",
    ) for row in _chronological_rows(rows)]

def fetch_alpha_vantage_fx_daily(
    from_currency: str, to_currency: str, *, api_key: str, outputsize: str = "compact",
    timeout: float = 20.0,
) -> list[MarketBar]:
    base, quote = from_currency.strip().upper(), to_currency.strip().upper()
    if not base or not quote or base == quote:
        raise ValueError("two different currency codes are required")
    if outputsize not in {"compact", "full"}:
        raise ValueError("outputsize must be compact or full")
    rows = _download_csv(
        {"function": "FX_DAILY", "from_symbol": base, "to_symbol": quote, "outputsize": outputsize},
        api_key, timeout,
    )
    return [MarketBar(
        instrument_id=f"{base}/{quote}", asset_class=AssetClass.FX,
        venue="ALPHAVANTAGE_DATA", timestamp=_date_label(row["timestamp"]),
        timeframe="1d", open=Decimal(row["open"]), high=Decimal(row["high"]),
        low=Decimal(row["low"]), close=Decimal(row["close"]), volume=Decimal("0"),
        volume_unit="not_available", currency=quote, volume_type=VolumeType.NOT_AVAILABLE,
        source="alpha_vantage_fx_daily", adjustment="unadjusted",
    ) for row in _chronological_rows(rows)]
