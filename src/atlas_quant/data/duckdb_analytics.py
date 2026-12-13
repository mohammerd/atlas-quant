"""DuckDB-backed summaries for Atlas Parquet market datasets."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlas_quant.data.parquet_store import read_parquet_metadata, sha256_file


def _timestamp_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("DuckDB returned a timezone-naive dataset timestamp")
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value)


def profile_parquet(path: str | Path) -> dict[str, object]:
    """Profile row counts and per-series coverage without loading rows into Python."""
    source = Path(path).expanduser()
    metadata = read_parquet_metadata(source)
    try:
        import duckdb
    except ImportError as exc:
        raise RuntimeError(
            "DuckDB profiling requires the optional data dependencies; "
            "install them with python -m pip install -e '.[data]'."
        ) from exc

    connection = duckdb.connect(database=":memory:")
    try:
        row_count_result = connection.execute(
            "SELECT COUNT(*) FROM read_parquet(?)",
            [str(source)],
        ).fetchone()
        if row_count_result is None:
            raise ValueError("DuckDB did not return a Parquet row count")
        row_count = int(row_count_result[0])
        grouped_rows = connection.execute(
            """
            SELECT
                instrument_id,
                asset_class,
                venue,
                timeframe,
                currency,
                COUNT(*) AS observations,
                MIN(timestamp) AS start_timestamp,
                MAX(timestamp) AS end_timestamp
            FROM read_parquet(?)
            GROUP BY instrument_id, asset_class, venue, timeframe, currency
            ORDER BY instrument_id, venue, timeframe, currency
            """,
            [str(source)],
        ).fetchall()
    finally:
        connection.close()

    series = [
        {
            "instrument_id": row[0],
            "asset_class": row[1],
            "venue": row[2],
            "timeframe": row[3],
            "currency": row[4],
            "observations": int(row[5]),
            "start_timestamp": _timestamp_text(row[6]),
            "end_timestamp": _timestamp_text(row[7]),
        }
        for row in grouped_rows
    ]
    return {
        "schema_version": "atlas.dataset-profile.v1",
        "parquet_schema_version": "atlas.market-bars.parquet.v1",
        "file_name": source.name,
        "sha256": sha256_file(source),
        "row_count": row_count,
        "series_count": len(series),
        "series": series,
        "source_metadata": metadata,
        "validation_scope": (
            "schema_verified_and_duckdb_profiled; full OHLC validation "
            "requires atlas data validate-parquet"
        ),
    }
