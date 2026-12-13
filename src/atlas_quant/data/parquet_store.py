"""Typed Parquet snapshots for Atlas canonical market bars.

The Parquet file is an analytical snapshot, not a replacement for the SQLite
paper ledger or the source provider's data licence.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC
from decimal import Decimal
from hashlib import sha256
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from atlas_quant.data.validation import validate_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType

SCHEMA_VERSION = "atlas.market-bars.parquet.v1"
_FIELDS = (
    "instrument_id", "asset_class", "venue", "timestamp", "timeframe",
    "open", "high", "low", "close", "volume", "volume_unit", "currency",
    "volume_type", "source", "adjustment",
)
_DECIMAL_FIELDS = ("open", "high", "low", "close", "volume")
_USER_METADATA_PREFIX = "atlas.user."


def sha256_file(path: str | Path) -> str:
    """Hash a file incrementally so large snapshots need not fit in memory."""
    digest = sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_pyarrow() -> tuple[Any, Any]:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise RuntimeError(
            "Parquet support requires the optional data dependencies; "
            "install them with python -m pip install -e '.[data]'."
        ) from exc
    return pa, pq


def _decimal_arrow_type(pa: Any, values: Sequence[Decimal]) -> Any:
    """Choose a lossless common decimal128 type for one numeric column."""
    if not values:
        raise ValueError("cannot infer a decimal type from an empty column")
    if any(not isinstance(value, Decimal) or not value.is_finite() for value in values):
        raise ValueError("Parquet decimal columns require finite Decimal values")

    scale = max(max(-value.as_tuple().exponent, 0) for value in values)
    precision = max(
        max(1, len(value.as_tuple().digits) + value.as_tuple().exponent + scale)
        for value in values
    )
    precision = max(precision, scale, 1)
    if precision > 38:
        raise ValueError(
            "Parquet decimal precision exceeds 38 digits; reduce source precision "
            "explicitly rather than silently converting prices to floating point"
        )
    return pa.decimal128(precision, scale)


def _build_schema(pa: Any, bars: Sequence[MarketBar], metadata: Mapping[str, str] | None) -> Any:
    fields = [
        pa.field("instrument_id", pa.string(), nullable=False),
        pa.field("asset_class", pa.string(), nullable=False),
        pa.field("venue", pa.string(), nullable=False),
        pa.field("timestamp", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("timeframe", pa.string(), nullable=False),
        *[
            pa.field(name, _decimal_arrow_type(pa, [getattr(bar, name) for bar in bars]), nullable=False)
            for name in _DECIMAL_FIELDS
        ],
        pa.field("volume_unit", pa.string(), nullable=False),
        pa.field("currency", pa.string(), nullable=False),
        pa.field("volume_type", pa.string(), nullable=False),
        pa.field("source", pa.string(), nullable=False),
        pa.field("adjustment", pa.string(), nullable=False),
    ]
    encoded_metadata = {
        b"atlas.format": b"canonical-market-bars",
        b"atlas.schema_version": SCHEMA_VERSION.encode("utf-8"),
        b"atlas.timestamp_policy": b"UTC",
        b"atlas.decimal_policy": b"decimal128-exact-no-float-conversion",
    }
    for key, value in (metadata or {}).items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", key):
            raise ValueError(f"invalid Parquet metadata key: {key!r}")
        if not isinstance(value, str):
            raise ValueError("Parquet metadata values must be strings")
        encoded_metadata[(_USER_METADATA_PREFIX + key).encode("utf-8")] = value.encode("utf-8")
    return pa.schema(fields, metadata=encoded_metadata)


def _validate_arrow_schema(schema: Any, pa: Any) -> None:
    if schema.names != list(_FIELDS):
        raise ValueError("Parquet columns do not match the Atlas canonical market-bar schema")
    for name in (
        "instrument_id", "asset_class", "venue", "timeframe", "volume_unit",
        "currency", "volume_type", "source", "adjustment",
    ):
        if not pa.types.is_string(schema.field(name).type):
            raise ValueError(f"Parquet column {name} must be a string")
    timestamp_type = schema.field("timestamp").type
    if (
        not pa.types.is_timestamp(timestamp_type)
        or timestamp_type.unit != "us"
        or timestamp_type.tz != "UTC"
    ):
        raise ValueError("Parquet timestamp must use microseconds and the UTC timezone")
    for name in _DECIMAL_FIELDS:
        if not pa.types.is_decimal(schema.field(name).type):
            raise ValueError(f"Parquet column {name} must use an exact Arrow decimal type")


def read_parquet_metadata(path: str | Path) -> dict[str, str]:
    """Read and validate Atlas schema metadata without materialising market bars."""
    source = Path(path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"Parquet dataset does not exist: {source}")
    pa, pq = _load_pyarrow()
    parquet_file = pq.ParquetFile(source)
    schema = parquet_file.schema_arrow
    _validate_arrow_schema(schema, pa)
    raw_metadata = schema.metadata or {}
    if raw_metadata.get(b"atlas.format") != b"canonical-market-bars":
        raise ValueError("Parquet file is missing the Atlas market-bar format marker")
    if raw_metadata.get(b"atlas.schema_version") != SCHEMA_VERSION.encode("utf-8"):
        raise ValueError("unsupported or missing Atlas Parquet schema version")
    return {
        key.decode("utf-8")[len(_USER_METADATA_PREFIX):]: value.decode("utf-8")
        for key, value in raw_metadata.items()
        if key.startswith(_USER_METADATA_PREFIX.encode("utf-8"))
    }


def write_bars_parquet(
    path: str | Path,
    bars: Sequence[MarketBar],
    *,
    metadata: Mapping[str, str] | None = None,
    overwrite: bool = False,
) -> str:
    """Write validated canonical bars atomically and return the Parquet SHA-256."""
    materialized = list(bars)
    if not materialized:
        raise ValueError("cannot write an empty market-bar dataset")
    report = validate_bars(materialized)
    if not report.is_valid:
        issue_codes = ", ".join(sorted({issue.code for issue in report.issues}))
        raise ValueError(f"market data failed validation: {issue_codes}")

    destination = Path(path).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and not overwrite:
        raise FileExistsError(f"Parquet destination already exists: {destination}")

    pa, pq = _load_pyarrow()
    schema = _build_schema(pa, materialized, metadata)
    columns: dict[str, list[Any]] = {
        "instrument_id": [bar.instrument_id for bar in materialized],
        "asset_class": [bar.asset_class.value for bar in materialized],
        "venue": [bar.venue for bar in materialized],
        "timestamp": [bar.timestamp.astimezone(UTC) for bar in materialized],
        "timeframe": [bar.timeframe for bar in materialized],
        "open": [bar.open for bar in materialized],
        "high": [bar.high for bar in materialized],
        "low": [bar.low for bar in materialized],
        "close": [bar.close for bar in materialized],
        "volume": [bar.volume for bar in materialized],
        "volume_unit": [bar.volume_unit for bar in materialized],
        "currency": [bar.currency for bar in materialized],
        "volume_type": [bar.volume_type.value for bar in materialized],
        "source": [bar.source for bar in materialized],
        "adjustment": [bar.adjustment for bar in materialized],
    }
    arrays = [
        pa.array(columns[field.name], type=field.type, from_pandas=False)
        for field in schema
    ]
    table = pa.Table.from_arrays(arrays, schema=schema)

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{destination.name}.",
            suffix=".tmp",
            dir=destination.parent,
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
        pq.write_table(
            table,
            temporary_path,
            compression="zstd",
            version="2.6",
            write_statistics=True,
        )
        if overwrite:
            os.replace(temporary_path, destination)
        else:
            # A same-directory hard link makes the no-overwrite check atomic.
            os.link(temporary_path, destination)
            temporary_path.unlink()
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    return sha256_file(destination)


def read_bars_parquet(path: str | Path) -> list[MarketBar]:
    """Read an Atlas Parquet snapshot back into exact canonical domain records."""
    source = Path(path).expanduser()
    read_parquet_metadata(source)
    _, pq = _load_pyarrow()
    table = pq.read_table(source)
    bars: list[MarketBar] = []
    for row_number, row in enumerate(table.to_pylist(), start=1):
        missing = [name for name in _FIELDS if row[name] is None]
        if missing:
            raise ValueError(
                f"Parquet row {row_number} has null values in required columns: {', '.join(missing)}"
            )
        timestamp = row["timestamp"]
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError(f"Parquet row {row_number} timestamp is not timezone-aware")
        try:
            bars.append(MarketBar(
                instrument_id=row["instrument_id"],
                asset_class=AssetClass(row["asset_class"]),
                venue=row["venue"],
                timestamp=timestamp.astimezone(UTC),
                timeframe=row["timeframe"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row["volume"],
                volume_unit=row["volume_unit"],
                currency=row["currency"],
                volume_type=VolumeType(row["volume_type"]),
                source=row["source"],
                adjustment=row["adjustment"],
            ))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Parquet row {row_number} violates the Atlas market-bar contract"
            ) from exc

    report = validate_bars(bars)
    if not report.is_valid:
        issue_codes = ", ".join(sorted({issue.code for issue in report.issues}))
        raise ValueError(f"Parquet market data failed validation: {issue_codes}")
    return bars
