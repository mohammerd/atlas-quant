"""CSV market-data adapter for reproducible local experiments."""
from __future__ import annotations
import csv
import io
from datetime import UTC, datetime
from hashlib import sha256
from decimal import Decimal, InvalidOperation
from pathlib import Path
from atlas_quant.models import AssetClass, MarketBar, VolumeType

REQUIRED_COLUMNS = {
    "instrument_id", "asset_class", "venue", "timestamp", "timeframe", "open", "high",
    "low", "close", "volume", "volume_unit", "currency", "volume_type", "source", "adjustment",
}

def _decimal(value: str, column: str, row: int) -> Decimal:
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"row {row}: {column} must be decimal") from exc
    if not parsed.is_finite():
        raise ValueError(f"row {row}: {column} must be finite")
    return parsed

def _timestamp(value: str, row: int) -> datetime:
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(f"row {row}: timestamp must be ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"row {row}: timestamp must include timezone")
    return parsed.astimezone(UTC)

def read_bars_with_checksum(path: str | Path) -> tuple[list[MarketBar], str]:
    """Parse one byte snapshot and return its SHA-256 for exact run provenance."""
    raw = Path(path).read_bytes()
    checksum = sha256(raw).hexdigest()
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
    if missing:
        raise ValueError(f"CSV missing columns: {', '.join(sorted(missing))}")
    bars = []
    for row_number, row in enumerate(reader, start=2):
        if row.get(None) is not None:
            raise ValueError(f"row {row_number}: contains unexpected extra CSV fields")
        missing_values = [
            column
            for column in REQUIRED_COLUMNS
            if not isinstance(row.get(column), str) or not row[column].strip()
        ]
        if missing_values:
            raise ValueError(
                f"row {row_number}: missing or empty values for columns: "
                f"{', '.join(sorted(missing_values))}"
            )
        bars.append(MarketBar(
            instrument_id=row["instrument_id"].strip(),
            asset_class=AssetClass(row["asset_class"].strip().lower()),
            venue=row["venue"].strip(),
            timestamp=_timestamp(row["timestamp"], row_number),
            timeframe=row["timeframe"].strip(),
            open=_decimal(row["open"], "open", row_number),
            high=_decimal(row["high"], "high", row_number),
            low=_decimal(row["low"], "low", row_number),
            close=_decimal(row["close"], "close", row_number),
            volume=_decimal(row["volume"], "volume", row_number),
            volume_unit=row["volume_unit"].strip(),
            currency=row["currency"].strip(),
            volume_type=VolumeType(row["volume_type"].strip().lower()),
            source=row["source"].strip(),
            adjustment=row["adjustment"].strip(),
        ))
    return bars, checksum


def read_bars(path: str | Path) -> list[MarketBar]:
    """Read canonical OHLC bars from a UTF-8 CSV file."""
    bars, _ = read_bars_with_checksum(path)
    return bars
def write_bars(path: str | Path, bars: list[MarketBar]) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    columns = [
        "instrument_id", "asset_class", "venue", "timestamp", "timeframe",
        "open", "high", "low", "close", "volume", "volume_unit", "currency",
        "volume_type", "source", "adjustment",
    ]
    with destination.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for bar in bars:
            writer.writerow({
                "instrument_id": bar.instrument_id, "asset_class": bar.asset_class.value,
                "venue": bar.venue,
                "timestamp": bar.timestamp.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                "timeframe": bar.timeframe, "open": str(bar.open), "high": str(bar.high),
                "low": str(bar.low), "close": str(bar.close), "volume": str(bar.volume),
                "volume_unit": bar.volume_unit, "currency": bar.currency,
                "volume_type": bar.volume_type.value, "source": bar.source,
                "adjustment": bar.adjustment,
            })
