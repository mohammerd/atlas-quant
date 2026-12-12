"""Dataset provenance manifests with checksum verification.

Manifests describe a local CSV snapshot. They do not authenticate a provider,
grant data rights, validate market data, or prove Shariah permissibility.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from atlas_quant.data.validation import validate_bars
from atlas_quant.models import MarketBar

MANIFEST_SCHEMA = "atlas.dataset-manifest.v1"
_SECRET_KEY_PARTS = ("api_key", "apikey", "token", "secret", "authorization", "signature")
_SECRET_PARAMETER_PARTS = (
    "apikey", "auth", "token", "secret", "authorization", "signature",
    "password", "passwd", "passphrase", "credential", "accesskey", "privatekey", "bearer",
)


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    """Provenance metadata for one immutable-by-checksum CSV snapshot."""

    schema_version: str
    file_name: str
    sha256: str
    row_count: int
    created_at: str
    retrieved_at: str | None
    provider: str
    endpoint: str
    request_parameters: dict[str, str]
    instrument_id: str
    asset_class: str
    venue: str
    timeframe: str
    currency: str
    source: str
    start_timestamp: str
    end_timestamp: str
    adjustment_policy: str
    corporate_action_coverage: str
    data_rights_status: str


def default_manifest_path(data_path: str | Path) -> Path:
    """Return the sidecar path used for a data CSV."""
    path = Path(data_path)
    return path.with_name(f"{path.name}.manifest.json")


def _timestamp_text(value: datetime | None, field_name: str) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _single_value(bars: Sequence[MarketBar], field_name: str) -> str:
    values = {
        str(getattr(bar, field_name).value)
        if field_name == "asset_class"
        else str(getattr(bar, field_name))
        for bar in bars
    }
    if len(values) != 1:
        raise ValueError(f"dataset must contain one {field_name}; found {len(values)}")
    value = next(iter(values))
    if not value.strip():
        raise ValueError(f"dataset {field_name} must not be empty")
    return value


def _validate_endpoint(value: str) -> str:
    endpoint = value.strip()
    if not endpoint:
        raise ValueError("endpoint must not be empty")
    parts = urlsplit(endpoint)
    if parts.username is not None or parts.password is not None:
        raise ValueError("endpoint must not contain embedded credentials")
    if parts.query or parts.fragment:
        raise ValueError("endpoint must be a base URL without query or fragment")
    if any(part in endpoint.casefold() for part in _SECRET_KEY_PARTS):
        raise ValueError("endpoint must not contain credential-like text")
    return endpoint


def _validate_timestamp(value: str, field_name: str) -> None:
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(f"manifest {field_name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"manifest {field_name} must include a timezone")


def _safe_parameters(parameters: Mapping[str, str] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in (parameters or {}).items():
        normalized_key = str(key).strip()
        if not normalized_key:
            raise ValueError("request parameter names must not be empty")
        normalized_name = re.sub(
            r"([a-z0-9])([A-Z])", r"\1_\2", normalized_key
        ).casefold()
        normalized_parts = tuple(
            part for part in re.split(r"[^a-z0-9]+", normalized_name) if part
        )
        normalized_compact = "".join(normalized_parts)
        if any(part in normalized_compact for part in _SECRET_PARAMETER_PARTS) or (
            "key" in normalized_parts
        ):
            raise ValueError(f"secret-like request parameter is not allowed: {normalized_key}")
        if not isinstance(value, str):
            raise ValueError("request parameter values must be strings")
        result[normalized_key] = value
    return dict(sorted(result.items()))


def create_dataset_manifest(
    data_path: str | Path,
    bars: Sequence[MarketBar],
    *,
    provider: str,
    endpoint: str,
    retrieved_at: datetime | None = None,
    request_parameters: Mapping[str, str] | None = None,
    corporate_action_coverage: str = "not_assessed",
    manifest_path: str | Path | None = None,
) -> DatasetManifest:
    """Create a sidecar manifest for a CSV that has already been written."""
    path = Path(data_path)
    if not path.is_file():
        raise FileNotFoundError(f"dataset CSV does not exist: {path}")
    if not bars:
        raise ValueError("cannot create a manifest for an empty dataset")

    from atlas_quant.data.csv_provider import read_bars

    csv_bars = read_bars(path)
    if list(bars) != csv_bars:
        raise ValueError("provided bars do not exactly match the CSV contents")
    report = validate_bars(csv_bars)
    if not report.is_valid:
        raise ValueError(f"cannot manifest invalid data: {len(report.issues)} issue(s)")
    bars = csv_bars

    provider_name = provider.strip()
    endpoint_value = _validate_endpoint(endpoint)
    coverage = corporate_action_coverage.strip()
    if not provider_name or not coverage:
        raise ValueError("provider and corporate_action_coverage are required")

    instrument_id = _single_value(bars, "instrument_id")
    asset_class = _single_value(bars, "asset_class")
    venue = _single_value(bars, "venue")
    timeframe = _single_value(bars, "timeframe")
    currency = _single_value(bars, "currency")
    source = _single_value(bars, "source")
    adjustment_policy = _single_value(bars, "adjustment")

    timestamps = [bar.timestamp.astimezone(UTC) for bar in bars]
    data_hash = sha256(path.read_bytes()).hexdigest()
    manifest = DatasetManifest(
        schema_version=MANIFEST_SCHEMA,
        file_name=path.name,
        sha256=data_hash,
        row_count=len(bars),
        created_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        retrieved_at=_timestamp_text(retrieved_at, "retrieved_at"),
        provider=provider_name,
        endpoint=endpoint_value,
        request_parameters=_safe_parameters(request_parameters),
        instrument_id=instrument_id,
        asset_class=asset_class,
        venue=venue,
        timeframe=timeframe,
        currency=currency,
        source=source,
        start_timestamp=min(timestamps).isoformat().replace("+00:00", "Z"),
        end_timestamp=max(timestamps).isoformat().replace("+00:00", "Z"),
        adjustment_policy=adjustment_policy,
        corporate_action_coverage=coverage,
        data_rights_status="unverified",
    )
    destination = Path(manifest_path) if manifest_path is not None else default_manifest_path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f"{destination.name}.tmp")
    try:
        temporary.write_text(
            json.dumps(asdict(manifest), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(destination)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return manifest


def read_dataset_manifest(manifest_path: str | Path) -> DatasetManifest:
    """Read and validate the supported manifest schema."""
    path = Path(manifest_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read dataset manifest: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("dataset manifest must be a JSON object")

    expected = set(DatasetManifest.__dataclass_fields__)
    if set(payload) != expected:
        missing = sorted(expected - set(payload))
        extra = sorted(set(payload) - expected)
        raise ValueError(f"manifest fields mismatch; missing={missing}, extra={extra}")
    if payload["schema_version"] != MANIFEST_SCHEMA:
        raise ValueError(f"unsupported manifest schema: {payload['schema_version']}")
    if not isinstance(payload["sha256"], str) or not re.fullmatch(
        r"[0-9a-f]{64}", payload["sha256"]
    ):
        raise ValueError("manifest sha256 must be a lowercase 64-character hex digest")
    if isinstance(payload["row_count"], bool) or not isinstance(payload["row_count"], int):
        raise ValueError("manifest row_count must be an integer")
    if payload["row_count"] < 1:
        raise ValueError("manifest row_count must be positive")
    string_fields = expected - {"row_count", "retrieved_at", "request_parameters"}
    if not all(
        isinstance(payload[field], str) and payload[field].strip()
        for field in string_fields
    ):
        raise ValueError("manifest text fields must be non-empty strings")
    timestamp_fields = ("created_at", "start_timestamp", "end_timestamp")
    for field_name in timestamp_fields:
        _validate_timestamp(payload[field_name], field_name)
    if payload["retrieved_at"] is not None:
        if not isinstance(payload["retrieved_at"], str):
            raise ValueError("manifest retrieved_at must be an ISO timestamp or null")
        _validate_timestamp(payload["retrieved_at"], "retrieved_at")
    if not isinstance(payload["request_parameters"], dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in payload["request_parameters"].items()
    ):
        raise ValueError("manifest request_parameters must map strings to strings")
    safe_parameters = _safe_parameters(payload["request_parameters"])
    if safe_parameters != payload["request_parameters"]:
        raise ValueError("manifest request parameters are not in canonical order")
    _validate_endpoint(payload["endpoint"])
    return DatasetManifest(**payload)


def verify_dataset_manifest(
    data_path: str | Path,
    manifest_path: str | Path | None = None,
) -> DatasetManifest:
    """Verify that a CSV still matches its manifest checksum and filename."""
    path = Path(data_path)
    sidecar = Path(manifest_path) if manifest_path is not None else default_manifest_path(path)
    manifest = read_dataset_manifest(sidecar)
    if manifest.file_name != path.name:
        raise ValueError("manifest file_name does not match the dataset CSV")
    if not path.is_file():
        raise FileNotFoundError(f"dataset CSV does not exist: {path}")
    actual_hash = sha256(path.read_bytes()).hexdigest()
    if actual_hash != manifest.sha256:
        raise ValueError("dataset checksum mismatch; CSV changed after manifest creation")

    from atlas_quant.data.csv_provider import read_bars

    bars = read_bars(path)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"dataset no longer passes validation: {len(report.issues)} issue(s)")
    if len(bars) != manifest.row_count:
        raise ValueError("manifest row_count does not match the CSV")
    for field_name in (
        "instrument_id", "asset_class", "venue", "timeframe", "currency", "source", "adjustment"
    ):
        if _single_value(bars, field_name) != getattr(manifest, {
            "adjustment": "adjustment_policy",
        }.get(field_name, field_name)):
            raise ValueError(f"manifest {field_name} does not match the CSV")
    timestamps = [bar.timestamp.astimezone(UTC) for bar in bars]
    start = min(timestamps).isoformat().replace("+00:00", "Z")
    end = max(timestamps).isoformat().replace("+00:00", "Z")
    if start != manifest.start_timestamp or end != manifest.end_timestamp:
        raise ValueError("manifest time range does not match the CSV")
    return manifest
