"""Read-only inventory of canonical CSV and Atlas Parquet datasets for analyst workspaces."""
from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any

from atlas_quant.data.csv_provider import read_bars
from atlas_quant.data.dataset_manifest import default_manifest_path, verify_dataset_manifest
from atlas_quant.data.parquet_store import read_bars_parquet, read_parquet_metadata, sha256_file
from atlas_quant.data.validation import validate_bars

INVENTORY_SCHEMA = "atlas.dataset-inventory.v1"
_MAX_ISSUES = 25
_SUPPORTED_SUFFIXES = {".csv", ".parquet"}


def _dataset_paths(root: Path, limit: int) -> tuple[list[Path], bool]:
    """Find supported datasets without traversing hidden or symlinked paths."""
    found: list[Path] = []
    truncated = False
    for current, directory_names, file_names in os.walk(root, followlinks=False):
        current_path = Path(current)
        directory_names[:] = sorted(
            name
            for name in directory_names
            if not name.startswith(".") and not (current_path / name).is_symlink()
        )
        for name in sorted(file_names):
            candidate = current_path / name
            if (
                name.startswith(".")
                or candidate.suffix.casefold() not in _SUPPORTED_SUFFIXES
                or candidate.is_symlink()
                or not candidate.is_file()
            ):
                continue
            found.append(candidate)
            if len(found) > limit:
                truncated = True
                return found[:limit], truncated
    return found, truncated


def _unique_value(bars: list[Any], field_name: str) -> str | None:
    values = {
        str(getattr(bar, field_name).value)
        if field_name == "asset_class"
        else str(getattr(bar, field_name))
        for bar in bars
    }
    if not values:
        return None
    if len(values) == 1:
        return next(iter(values))
    return "mixed"


def _inventory_record(root: Path, path: Path) -> dict[str, object]:
    relative_path = path.relative_to(root).as_posix()
    dataset_format = path.suffix.casefold().lstrip(".")
    is_csv = dataset_format == "csv"
    sidecar = default_manifest_path(path) if is_csv else None
    try:
        file_size_bytes = path.stat().st_size
    except OSError:
        file_size_bytes = 0

    unreadable_code = "csv_unreadable" if is_csv else "parquet_unreadable"
    record: dict[str, object] = {
        "id": relative_path,
        "file_name": path.name,
        "relative_path": relative_path,
        "dataset_format": dataset_format,
        "file_size_bytes": file_size_bytes,
        "sha256": None,
        "instrument_ids": [],
        "asset_class": None,
        "venues": [],
        "timeframes": [],
        "currencies": [],
        "sources": [],
        "adjustment_policies": [],
        "observations": 0,
        "valid_rows": 0,
        "start_timestamp": None,
        "end_timestamp": None,
        "validation_status": "unreadable",
        "validation_issue_count": 1,
        "validation_issues": [
            {"code": unreadable_code, "message": "Dataset could not be parsed or validated."}
        ],
        # A Parquet file has embedded metadata, not a detached manifest. Its
        # embedded fields below are descriptive claims and never upgrade this
        # manifest or data-rights status.
        "manifest_status": "missing" if sidecar is None or not sidecar.exists() else "invalid",
        "manifest_provider": None,
        "manifest_retrieved_at": None,
        "data_rights_status": "unverified",
        "corporate_action_coverage": "not_recorded",
        "manifest_adjustment_policy": None,
        "embedded_source_csv_sha256_claim": None,
        "embedded_source_manifest_status_claim": None,
        "embedded_source_manifest_sha256_claim": None,
        "embedded_source_provider_claim": None,
        "embedded_data_rights_status_claim": None,
    }

    try:
        record["sha256"] = sha256_file(path)
        if is_csv:
            bars = read_bars(path)
        else:
            metadata = read_parquet_metadata(path)
            bars = read_bars_parquet(path)
            record.update(
                {
                    "embedded_source_csv_sha256_claim": metadata.get("source_csv_sha256"),
                    "embedded_source_manifest_status_claim": metadata.get("source_manifest_status"),
                    "embedded_source_manifest_sha256_claim": metadata.get("source_manifest_sha256"),
                    "embedded_source_provider_claim": metadata.get("source_provider"),
                    "embedded_data_rights_status_claim": metadata.get(
                        "source_data_rights_status"
                    ),
                }
            )

        report = validate_bars(bars)
        record.update(
            {
                "instrument_ids": sorted({bar.instrument_id for bar in bars}),
                "asset_class": _unique_value(bars, "asset_class"),
                "venues": sorted({bar.venue for bar in bars}),
                "timeframes": sorted({bar.timeframe for bar in bars}),
                "currencies": sorted({bar.currency for bar in bars}),
                "sources": sorted({bar.source for bar in bars}),
                "adjustment_policies": sorted({bar.adjustment for bar in bars}),
                "observations": len(bars),
                "valid_rows": report.valid_rows,
                "start_timestamp": min(
                    (bar.timestamp.astimezone(UTC) for bar in bars), default=None
                ).isoformat().replace("+00:00", "Z")
                if bars
                else None,
                "end_timestamp": max(
                    (bar.timestamp.astimezone(UTC) for bar in bars), default=None
                ).isoformat().replace("+00:00", "Z")
                if bars
                else None,
                "validation_status": "valid" if report.is_valid else "invalid",
                "validation_issue_count": len(report.issues),
                "validation_issues": [
                    {
                        "code": issue.code,
                        "message": issue.message,
                        "row_number": issue.row_number,
                    }
                    for issue in report.issues[:_MAX_ISSUES]
                ],
            }
        )
    except (OSError, ValueError, RuntimeError, AttributeError, TypeError, KeyError):
        # The inventory reports unreadable files without exposing local paths or
        # arbitrary parser exception text in the browser.
        pass

    if sidecar is not None:
        if sidecar.is_symlink():
            record["manifest_status"] = "invalid"
        elif sidecar.is_file():
            try:
                manifest = verify_dataset_manifest(path)
                record.update(
                    {
                        "manifest_status": "verified",
                        "manifest_provider": manifest.provider,
                        "manifest_retrieved_at": manifest.retrieved_at,
                        "data_rights_status": manifest.data_rights_status,
                        "corporate_action_coverage": manifest.corporate_action_coverage,
                        "manifest_adjustment_policy": manifest.adjustment_policy,
                    }
                )
            except (OSError, ValueError, RuntimeError):
                record["manifest_status"] = "invalid"

    return record


def build_dataset_inventory(
    root_path: str | Path = "datasets",
    *,
    max_files: int = 1000,
) -> dict[str, object]:
    """Build a metadata-only CSV/Parquet inventory; raw observations are never returned."""
    if isinstance(max_files, bool) or not isinstance(max_files, int) or not 1 <= max_files <= 10000:
        raise ValueError("max_files must be an integer between 1 and 10000")

    root = Path(root_path).expanduser()
    root_label = root.name if root.is_absolute() else root.as_posix()
    if root.exists() and not root.is_dir():
        raise ValueError("dataset inventory root must be a directory")

    if not root.exists():
        records: list[dict[str, object]] = []
        truncated = False
    else:
        resolved_root = root.resolve()
        paths, truncated = _dataset_paths(resolved_root, max_files)
        records = [_inventory_record(resolved_root, path) for path in paths]

    summary = {
        "valid": sum(record["validation_status"] == "valid" for record in records),
        "invalid": sum(record["validation_status"] != "valid" for record in records),
        "manifest_verified": sum(record["manifest_status"] == "verified" for record in records),
        "manifest_missing": sum(record["manifest_status"] == "missing" for record in records),
        "manifest_invalid": sum(record["manifest_status"] == "invalid" for record in records),
        "data_rights_unverified": sum(
            record["data_rights_status"] != "verified" for record in records
        ),
    }

    return {
        "schema_version": INVENTORY_SCHEMA,
        "generated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "root": root_label,
        "root_exists": root.exists(),
        "dataset_count": len(records),
        "truncated": truncated,
        "summary": summary,
        "datasets": records,
    }


def write_dataset_inventory(
    inventory: dict[str, object],
    output_path: str | Path,
) -> Path:
    """Write an inventory report atomically as UTF-8 JSON."""
    destination = Path(output_path).expanduser()
    temporary = destination.with_name(destination.name + ".tmp")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        temporary.write_text(
            json.dumps(inventory, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        temporary.replace(destination)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return destination
