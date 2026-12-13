"""Unified, provenance-aware loading for CSV and Parquet research inputs."""
from __future__ import annotations

from pathlib import Path

from atlas_quant.data.csv_provider import read_bars_with_checksum
from atlas_quant.data.dataset_manifest import default_manifest_path, verify_dataset_manifest
from atlas_quant.data.parquet_store import (
    read_bars_parquet,
    read_parquet_metadata,
    sha256_file,
)
from atlas_quant.models import MarketBar


def load_research_input(
    path: str | Path,
) -> tuple[list[MarketBar], str, dict[str, object]]:
    """Load one validated CSV/Parquet snapshot and return its byte hash and provenance.

    CSV provenance is verified against its sidecar manifest when present.
    Parquet metadata is treated as embedded descriptive claims, not as an
    independently authenticated source manifest or data-rights attestation.
    """
    source = Path(path).expanduser()
    suffix = source.suffix.casefold()

    if suffix == ".csv":
        bars, digest = read_bars_with_checksum(source)
        sidecar = default_manifest_path(source)
        if sidecar.exists():
            manifest = verify_dataset_manifest(source)
            if manifest.sha256 != digest:
                raise ValueError(
                    "dataset changed after it was loaded; restart the research run "
                    "with a stable input file"
                )
            provenance: dict[str, object] = {
                "status": "verified",
                "manifest_path": str(sidecar),
                "sha256": manifest.sha256,
                "provider": manifest.provider,
                "retrieved_at": manifest.retrieved_at,
                "data_rights_status": manifest.data_rights_status,
                "adjustment_policy": manifest.adjustment_policy,
                "corporate_action_coverage": manifest.corporate_action_coverage,
            }
        else:
            provenance = {
                "status": "missing",
                "manifest_path": str(sidecar),
                "warning": (
                    "No CSV manifest found; dataset provenance and source checksum "
                    "are not independently verified."
                ),
                "data_rights_status": "unverified",
            }
        provenance.update({
            "dataset_format": "csv",
            "dataset_sha256": digest,
        })
        return bars, digest, provenance

    if suffix == ".parquet":
        digest_before = sha256_file(source)
        metadata = read_parquet_metadata(source)
        bars = read_bars_parquet(source)
        digest_after = sha256_file(source)
        if digest_before != digest_after:
            raise ValueError(
                "Parquet dataset changed while it was being loaded; restart the research run"
            )
        digest = digest_after
        provenance = {
            # There is no detached manifest for the Parquet file itself.
            "status": "missing",
            "dataset_format": "parquet",
            "dataset_sha256": digest,
            "embedded_source_csv_sha256": metadata.get("source_csv_sha256"),
            "embedded_source_manifest_status_claim": metadata.get(
                "source_manifest_status", "missing"
            ),
            "embedded_source_manifest_sha256_claim": metadata.get(
                "source_manifest_sha256"
            ),
            "embedded_source_provider_claim": metadata.get("source_provider"),
            "embedded_data_rights_status_claim": metadata.get(
                "source_data_rights_status", "unverified"
            ),
            "warning": (
                "Parquet metadata is embedded descriptive information, not a signed "
                "provider attestation or independently verified manifest. The current "
                "Parquet file is identified by its own SHA-256 checksum."
            ),
        }
        return bars, digest, provenance

    raise ValueError("research input must be a canonical .csv or Atlas .parquet file")
