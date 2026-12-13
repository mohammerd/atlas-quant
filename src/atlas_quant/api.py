"""Loopback-only, authenticated, read-only dataset API for the local dashboard.

The service exposes dataset metadata and provenance verification results. It never
serves CSV contents and provides no mutation, provider-ingestion or trading routes.
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from atlas_quant.data.csv_provider import read_bars
from atlas_quant.data.dataset_manifest import (
    default_manifest_path,
    read_dataset_manifest,
    verify_dataset_manifest,
)
from atlas_quant.data.validation import validate_bars

API_PREFIX = "/api/v1"
MAX_DATASETS = 500
MAX_ISSUES = 50
DATASET_ID_PATTERN = re.compile(r"^[a-f0-9]{24}$")


def _dataset_id(relative_path: str) -> str:
    return hashlib.sha256(relative_path.encode("utf-8")).hexdigest()[:24]


def _manifest_fields(manifest: object) -> dict[str, object]:
    return {
        "instrument_id": manifest.instrument_id,
        "asset_class": manifest.asset_class,
        "venue": manifest.venue,
        "timeframe": manifest.timeframe,
        "currency": manifest.currency,
        "row_count": manifest.row_count,
        "provider": manifest.provider,
        "source": manifest.source,
        "start_timestamp": manifest.start_timestamp,
        "end_timestamp": manifest.end_timestamp,
        "adjustment_policy": manifest.adjustment_policy,
        "corporate_action_coverage": manifest.corporate_action_coverage,
        "data_rights_status": manifest.data_rights_status,
        "sha256": manifest.sha256,
    }


def _iter_dataset_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []

    found: list[Path] = []

    def raise_walk_error(error: OSError) -> None:
        raise error

    for current, directories, files in os.walk(
        root, topdown=True, followlinks=False, onerror=raise_walk_error
    ):
        current_path = Path(current)
        directories[:] = sorted(
            directory
            for directory in directories
            if not (current_path / directory).is_symlink()
        )
        for filename in files:
            candidate = current_path / filename
            if candidate.suffix.casefold() != ".csv":
                continue
            if candidate.is_symlink() or not candidate.is_file():
                continue
            resolved = candidate.resolve()
            if not resolved.is_relative_to(root):
                continue
            found.append(candidate)

    return sorted(found, key=lambda item: item.relative_to(root).as_posix().casefold())


def _file_metadata(path: Path, root: Path) -> dict[str, object]:
    relative_path = path.relative_to(root).as_posix()
    stat = path.stat()
    sidecar = default_manifest_path(path)
    manifest_status = "missing"
    manifest_fields: dict[str, object] | None = None

    if sidecar.is_symlink():
        manifest_status = "invalid"
    elif sidecar.is_file():
        try:
            manifest = read_dataset_manifest(sidecar)
        except (OSError, ValueError):
            manifest_status = "invalid"
        else:
            # A parseable sidecar is not called verified until the CSV is checked.
            manifest_status = "present_unverified"
            manifest_fields = _manifest_fields(manifest)

    return {
        "id": _dataset_id(relative_path),
        "file_name": path.name,
        "relative_path": relative_path,
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
        "manifest_status": manifest_status,
        "manifest": manifest_fields,
    }


def build_dataset_inventory(dataset_dir: str | Path) -> dict[str, object]:
    """Return metadata for local CSV files without reading their price rows."""
    root = Path(dataset_dir).expanduser().resolve()
    if not root.is_dir():
        return {
            "dataset_root_available": False,
            "datasets": [],
            "total_count": 0,
            "truncated": False,
        }

    paths = _iter_dataset_files(root)
    truncated = len(paths) > MAX_DATASETS
    selected = paths[:MAX_DATASETS]
    datasets = [_file_metadata(path, root) for path in selected]
    return {
        "dataset_root_available": True,
        "datasets": datasets,
        "total_count": len(paths),
        "truncated": truncated,
    }


def _safe_verification_error(error: Exception) -> str:
    """Map internal exception text to safe, path-free messages for API clients."""
    message = str(error).casefold()
    if "checksum mismatch" in message:
        return "The CSV checksum does not match the manifest."
    if "unsupported manifest schema" in message:
        return "The manifest schema is not supported by this Atlas version."
    if "fields mismatch" in message:
        return "The manifest fields do not match the supported schema."
    if "file_name does not match" in message:
        return "The manifest filename does not match this CSV."
    if "row_count" in message:
        return "The manifest row count does not match the CSV."
    if "time range" in message or "does not match the csv" in message:
        return "The manifest metadata does not match the CSV."
    if "manifest" in message:
        return "The dataset manifest could not be validated."
    return "The dataset could not be verified."


def _validation_result(path: Path) -> dict[str, object]:
    try:
        bars = read_bars(path)
    except (OSError, ValueError, KeyError, TypeError):
        return {
            "status": "error",
            "row_count": None,
            "valid_rows": None,
            "issues": [],
            "issue_count": 0,
            "message": "The CSV could not be parsed using the Atlas data contract.",
        }

    report = validate_bars(bars)
    issues = [
        {
            "code": issue.code,
            "message": issue.message,
            "row_number": issue.row_number,
        }
        for issue in report.issues[:MAX_ISSUES]
    ]
    return {
        "status": "valid" if report.is_valid else "invalid",
        "row_count": report.total_rows,
        "valid_rows": report.valid_rows,
        "issues": issues,
        "issue_count": len(report.issues),
        "issues_truncated": len(report.issues) > MAX_ISSUES,
        "message": None if report.is_valid else "The CSV contains data-quality issues.",
    }


def build_dataset_detail(dataset_dir: str | Path, dataset_id: str) -> dict[str, object] | None:
    """Return one dataset's metadata and on-demand validation/provenance result."""
    if not DATASET_ID_PATTERN.fullmatch(dataset_id):
        return None

    root = Path(dataset_dir).expanduser().resolve()
    if not root.is_dir():
        return None

    path = next(
        (
            candidate
            for candidate in _iter_dataset_files(root)
            if _dataset_id(candidate.relative_to(root).as_posix()) == dataset_id
        ),
        None,
    )
    if path is None:
        return None

    metadata = _file_metadata(path, root)
    validation = _validation_result(path)
    sidecar = default_manifest_path(path)

    provenance_status = "missing"
    provenance_error: str | None = None
    manifest = metadata["manifest"]

    if sidecar.is_symlink():
        provenance_status = "failed"
        provenance_error = "The manifest must be a regular file inside the dataset directory."
    elif sidecar.is_file():
        try:
            verified_manifest = verify_dataset_manifest(path, sidecar)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            provenance_status = "failed"
            provenance_error = _safe_verification_error(exc)
        else:
            provenance_status = "verified"
            manifest = _manifest_fields(verified_manifest)

    return {
        **metadata,
        "validation": validation,
        "provenance_status": provenance_status,
        "provenance_error": provenance_error,
        "manifest": manifest,
        "verification_scope": (
            "A successful result means this CSV matches its local manifest and passes "
            "the Atlas schema checks. It does not authenticate the provider or grant data rights."
        ),
    }


def create_server(
    dataset_dir: str | Path,
    token: str,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    """Create a loopback-only API server guarded by a bearer token."""
    if host != "127.0.0.1":
        raise ValueError("The Atlas dashboard API only supports the 127.0.0.1 loopback host.")
    if len(token) < 32:
        raise ValueError("ATLAS_DASHBOARD_API_TOKEN must contain at least 32 characters.")

    root = Path(dataset_dir).expanduser().resolve()
    expected_authorization = f"Bearer {token}"

    class ReadOnlyHandler(BaseHTTPRequestHandler):
        server_version = "AtlasReadOnlyAPI/1.0"
        sys_version = ""

        def _send_json(self, status: int, payload: dict[str, object]) -> None:
            body = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            supplied = self.headers.get("Authorization", "")
            return hmac.compare_digest(supplied, expected_authorization)

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return

            request_path = urlsplit(self.path).path
            if request_path == "/healthz":
                self._send_json(200, {"status": "ok", "api_version": "v1"})
                return
            if request_path == f"{API_PREFIX}/datasets":
                self._send_json(200, build_dataset_inventory(root))
                return

            prefix = f"{API_PREFIX}/datasets/"
            if request_path.startswith(prefix):
                dataset_id = request_path[len(prefix):]
                detail = build_dataset_detail(root, dataset_id)
                if detail is None:
                    self._send_json(404, {"error": "dataset_not_found"})
                    return
                self._send_json(200, detail)
                return

            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            self._send_json(405, {"error": "method_not_allowed"})

        def do_PUT(self) -> None:  # noqa: N802
            self._send_json(405, {"error": "method_not_allowed"})

        def do_PATCH(self) -> None:  # noqa: N802
            self._send_json(405, {"error": "method_not_allowed"})

        def do_DELETE(self) -> None:  # noqa: N802
            self._send_json(405, {"error": "method_not_allowed"})

    class LoopbackServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    return LoopbackServer((host, port), ReadOnlyHandler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="atlas-api",
        description="Run Atlas's local, read-only dataset API for the dashboard.",
    )
    parser.add_argument(
        "--dataset-dir",
        default=os.environ.get("ATLAS_DATASET_DIR", "datasets"),
        help="Dataset root directory (default: ATLAS_DATASET_DIR or ./datasets)",
    )
    parser.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1"])
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)

    token = os.environ.get("ATLAS_DASHBOARD_API_TOKEN", "")
    if len(token) < 32:
        print(
            "ATLAS ERROR: set ATLAS_DASHBOARD_API_TOKEN to a random value of at least 32 characters.",
            file=sys.stderr,
        )
        return 2
    if not 1 <= args.port <= 65535:
        print("ATLAS ERROR: --port must be between 1 and 65535.", file=sys.stderr)
        return 2

    try:
        server = create_server(args.dataset_dir, token, host=args.host, port=args.port)
    except (OSError, ValueError) as exc:
        print(f"ATLAS ERROR: {exc}", file=sys.stderr)
        return 2

    print(f"Atlas read-only dataset API listening at http://{args.host}:{args.port}")
    print(f"Dataset directory: {Path(args.dataset_dir).expanduser().resolve()}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Atlas read-only dataset API.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
