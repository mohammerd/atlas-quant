"""Built-in, fail-closed runtime factory for durable workspace agent jobs.

New workspaces receive a small, read-only BTC/ETH market-data starter dataset when
no operator manifest exists. Existing operator manifests remain authoritative.
Agent prompts and job context never supply paths, credentials, ledgers, or handlers.
"""

from __future__ import annotations

import atexit

from collections.abc import Callable, Mapping
from datetime import datetime
import json
import os
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

from atlas_quant.agents.runtime import AgentRuntime
from atlas_quant.agents.services import AgentToolServices, build_agent_tool_registry
from atlas_quant.agents.providers import build_agent_provider_from_environment
from atlas_quant.agents.providers.openai_compatible import (
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
)
from atlas_quant.compliance.policy import ReviewStatus, ShariahReview
from atlas_quant.data.binance_public import fetch_binance_spot_bars
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.paper.ledger import PaperLedger
from atlas_quant.market_data.client import MarketDataSnapshotClient
from atlas_quant.agents.market_data_tools import register_market_data_tools

_MANIFEST_NAME = "workspace.json"
_MAX_MANIFEST_BYTES = 256 * 1024
_MAX_DATASETS = 100
_MAX_REVIEWS = 500
_DEFAULT_MAX_OBSERVATIONS = 100_000


def _require_mapping(value: object, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{field_name} must be a JSON object with string keys")
    return value


def _require_text(value: object, field_name: str, *, max_length: int = 500) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    normalized = value.strip()
    if not normalized or len(normalized) > max_length:
        raise ValueError(f"{field_name} must contain 1-{max_length} characters")
    return normalized


def _workspace_path(
    workspace_dir: Path,
    relative_value: object,
    field_name: str,
    *,
    must_exist: bool,
) -> Path:
    raw = _require_text(relative_value, field_name, max_length=1024)
    relative = Path(raw)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"{field_name} must be a relative path within its workspace")
    try:
        resolved = (workspace_dir / relative).resolve(strict=must_exist)
        resolved.relative_to(workspace_dir)
    except (OSError, RuntimeError, ValueError):
        raise ValueError(f"{field_name} must resolve within its workspace") from None
    return resolved


def _parse_timestamp(value: object, field_name: str) -> datetime:
    raw = _require_text(value, field_name, max_length=80)
    candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        raise ValueError(f"{field_name} must be an ISO-8601 timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return parsed


def _load_reviews(value: object) -> dict[str, ShariahReview]:
    if value is None:
        return {}
    raw_reviews = _require_mapping(value, "shariah_reviews")
    if len(raw_reviews) > _MAX_REVIEWS:
        raise ValueError(f"shariah_reviews must not contain more than {_MAX_REVIEWS} entries")

    reviews: dict[str, ShariahReview] = {}
    expected = {
        "instrument_id",
        "status",
        "reviewer",
        "methodology",
        "decision_reference",
        "reviewed_at",
        "expires_at",
        "transaction_scope",
    }
    required = expected - {"transaction_scope"}

    for key, raw_review in raw_reviews.items():
        review = _require_mapping(raw_review, f"shariah_reviews.{key}")
        missing = required - set(review)
        unexpected = set(review) - expected
        if missing or unexpected:
            raise ValueError(f"shariah_reviews.{key} has missing or unsupported fields")
        instrument_id = _require_text(key, "review instrument_id", max_length=160)
        declared_id = _require_text(review["instrument_id"], "review instrument_id", max_length=160)
        if declared_id != instrument_id:
            raise ValueError("review map key must match its instrument_id")
        try:
            status = ReviewStatus(_require_text(review["status"], "review status", max_length=40))
        except ValueError:
            raise ValueError(f"shariah_reviews.{key}.status is unsupported") from None

        transaction_scope = _require_text(
            review.get("transaction_scope", "spot"),
            "review transaction_scope",
            max_length=40,
        )
        if transaction_scope != "spot":
            raise ValueError("agent workspace reviews are restricted to spot scope")

        reviewed_at = _parse_timestamp(review["reviewed_at"], "reviewed_at")
        expires_at = _parse_timestamp(review["expires_at"], "expires_at")
        if expires_at <= reviewed_at:
            raise ValueError(f"shariah_reviews.{key}.expires_at must follow reviewed_at")
        reviews[instrument_id] = ShariahReview(
            instrument_id=instrument_id,
            status=status,
            reviewer=_require_text(review["reviewer"], "reviewer", max_length=200),
            methodology=_require_text(review["methodology"], "methodology", max_length=1000),
            decision_reference=_require_text(
                review["decision_reference"], "decision_reference", max_length=500
            ),
            reviewed_at=reviewed_at,
            expires_at=expires_at,
            transaction_scope=transaction_scope,
        )
    return reviews


def _load_workspace_manifest(workspace_root: Path, workspace_id: UUID) -> dict[str, Any]:
    if not isinstance(workspace_id, UUID):
        raise TypeError("workspace_id must be a UUID")

    workspace_candidate = workspace_root / str(workspace_id)
    # Reject workspace-folder symlinks even when their targets remain inside
    # the configured root, because they can alias another tenant's directory.
    if workspace_candidate.is_symlink():
        raise FileNotFoundError("agent workspace directory must not be a symlink")
    try:
        workspace_dir = workspace_candidate.resolve(strict=True)
        if workspace_dir != workspace_candidate:
            raise ValueError("workspace directory path is not canonical")
        workspace_dir.relative_to(workspace_root)
    except (OSError, RuntimeError, ValueError):
        raise FileNotFoundError("agent workspace directory is missing or outside the configured root") from None
    if not workspace_dir.is_dir():
        raise FileNotFoundError("agent workspace directory is missing")

    manifest_path = workspace_dir / _MANIFEST_NAME
    try:
        resolved_manifest = manifest_path.resolve(strict=True)
        resolved_manifest.relative_to(workspace_dir)
        if not resolved_manifest.is_file():
            raise ValueError("workspace manifest must be a file")
        raw_bytes = resolved_manifest.read_bytes()
    except (OSError, RuntimeError, ValueError):
        raise ValueError("workspace manifest is missing or outside its workspace") from None
    if len(raw_bytes) > _MAX_MANIFEST_BYTES:
        raise ValueError("workspace manifest exceeds the 256 KB limit")
    try:
        document = json.loads(raw_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("workspace manifest must contain valid UTF-8 JSON") from None

    manifest = _require_mapping(document, "workspace manifest")
    allowed = {"datasets", "paper_ledger", "run_dir", "shariah_reviews", "max_dataset_observations"}
    required = {"datasets"}
    if required - set(manifest) or set(manifest) - allowed:
        raise ValueError("workspace manifest has missing or unsupported fields")

    raw_datasets = _require_mapping(manifest["datasets"], "datasets")
    if not raw_datasets or len(raw_datasets) > _MAX_DATASETS:
        raise ValueError(f"datasets must contain 1-{_MAX_DATASETS} registered datasets")

    datasets: dict[str, Path] = {}
    normalized_ids: set[str] = set()
    resolved_sources: set[Path] = set()
    for dataset_id, relative_path in raw_datasets.items():
        normalized_id = _require_text(dataset_id, "dataset_id", max_length=80)
        if normalized_id in normalized_ids:
            raise ValueError("dataset IDs must be unique after normalization")
        normalized_ids.add(normalized_id)
        source_path = _workspace_path(
            workspace_dir,
            relative_path,
            f"datasets.{normalized_id}",
            must_exist=True,
        )
        if not source_path.is_file():
            raise ValueError(f"dataset {normalized_id} must resolve to a file")
        if source_path in resolved_sources:
            raise ValueError("a dataset file may be registered only once per workspace")
        if source_path.suffix.casefold() not in {".csv", ".parquet"}:
            raise ValueError(f"dataset {normalized_id} must be CSV or Parquet")
        resolved_sources.add(source_path)
        datasets[normalized_id] = source_path

    ledger_path = _workspace_path(
        workspace_dir,
        manifest.get("paper_ledger", "paper-ledger.sqlite3"),
        "paper_ledger",
        must_exist=False,
    )
    if ledger_path.suffix.casefold() not in {".sqlite", ".sqlite3", ".db"}:
        raise ValueError("paper_ledger must use a SQLite database file")
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path = _workspace_path(
        workspace_dir, str(ledger_path.relative_to(workspace_dir)), "paper_ledger", must_exist=False
    )

    run_dir = _workspace_path(
        workspace_dir,
        manifest.get("run_dir", "runs"),
        "run_dir",
        must_exist=False,
    )
    run_dir.mkdir(parents=True, exist_ok=True)
    run_dir = _workspace_path(
        workspace_dir, str(run_dir.relative_to(workspace_dir)), "run_dir", must_exist=True
    )
    if not run_dir.is_dir():
        raise ValueError("run_dir must resolve to a directory")

    max_observations = manifest.get("max_dataset_observations", _DEFAULT_MAX_OBSERVATIONS)
    if (
        not isinstance(max_observations, int)
        or isinstance(max_observations, bool)
        or not 3 <= max_observations <= 1_000_000
    ):
        raise ValueError("max_dataset_observations must be between 3 and 1,000,000")

    return {
        "workspace_dir": workspace_dir,
        "datasets": datasets,
        "ledger_path": ledger_path,
        "run_dir": run_dir,
        "shariah_reviews": _load_reviews(manifest.get("shariah_reviews", {})),
        "max_dataset_observations": max_observations,
    }


def _ensure_default_workspace(workspace_root: Path, workspace_id: UUID) -> None:
    """Create a safe starter workspace from public Binance candles when none exists.

    The daemon filesystem is ephemeral, so this data is reproducibly re-created
    after a daemon replacement. User-supplied operator manifests are never changed.
    """
    if not isinstance(workspace_id, UUID):
        raise TypeError("workspace_id must be a UUID")

    workspace_dir = workspace_root / str(workspace_id)
    if workspace_dir.is_symlink():
        raise FileNotFoundError("agent workspace directory must not be a symlink")
    try:
        workspace_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        resolved_workspace = workspace_dir.resolve(strict=True)
        resolved_workspace.relative_to(workspace_root)
    except (OSError, RuntimeError, ValueError):
        raise FileNotFoundError("agent workspace directory is missing or outside the configured root") from None
    if resolved_workspace != workspace_dir or not resolved_workspace.is_dir():
        raise FileNotFoundError("agent workspace directory must be a canonical directory")

    manifest_path = resolved_workspace / _MANIFEST_NAME
    if manifest_path.exists() or manifest_path.is_symlink():
        return

    data_dir = resolved_workspace / "default-market-data"
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    datasets: dict[str, str] = {}
    for dataset_id, symbol in (("btc", "BTCUSDT"), ("eth", "ETHUSDT")):
        bars = fetch_binance_spot_bars(symbol, interval="1d", limit=365, timeout=20.0)
        if len(bars) < 3:
            raise RuntimeError(f"Binance returned too little historical data for {symbol}")
        filename = f"{symbol}-1d.csv"
        write_bars(data_dir / filename, bars)
        datasets[dataset_id] = f"default-market-data/{filename}"

    manifest = {
        "datasets": datasets,
        "paper_ledger": "state/paper-ledger.sqlite3",
        "run_dir": "state/runs",
        "max_dataset_observations": _DEFAULT_MAX_OBSERVATIONS,
        "shariah_reviews": {},
    }
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=resolved_workspace,
            prefix=".workspace-",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(manifest, temporary, ensure_ascii=False, separators=(",", ":"))
        os.replace(temporary_path, manifest_path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def build_runtime_factory() -> Callable[[UUID], AgentRuntime]:
    """Build one runtime per workspace using host-configured data and credentials.

    New workspaces get BTC and ETH daily starter datasets from Binance public market
    data. Existing operator-managed workspace.json files take precedence. The worker
    filesystem is treated as ephemeral; job results remain in the Neon job store.

    Set ATLAS_AGENT_RUNTIME_FACTORY to
    atlas_quant.agents.workspace_runtime:build_runtime_factory.
    """
    raw_root = os.environ.get("ATLAS_AGENT_WORKSPACE_ROOT", "").strip()
    if not raw_root:
        raise ValueError("ATLAS_AGENT_WORKSPACE_ROOT must be configured")
    try:
        workspace_root = Path(raw_root).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("ATLAS_AGENT_WORKSPACE_ROOT must be an existing directory") from None
    if not workspace_root.is_dir():
        raise ValueError("ATLAS_AGENT_WORKSPACE_ROOT must be an existing directory")

    selected_provider = os.environ.get("ATLAS_AGENT_PROVIDER", "openai_compatible").strip().lower()
    if selected_provider == "openai_compatible":
        # Keep the module-level provider seam for isolated workspace-runtime tests.
        provider = OpenAICompatibleProvider(OpenAICompatibleConfig.from_environment())
    else:
        provider = build_agent_provider_from_environment()
    # Live market data is optional until the shared Redis feed is provisioned.
    # The same public feed client is read-only and shared across workspace runtimes.
    market_data_url = os.environ.get("ATLAS_MARKET_DATA_REDIS_URL", "").strip()
    market_data_client = MarketDataSnapshotClient(market_data_url) if market_data_url else None
    if market_data_client is not None:
        atexit.register(market_data_client.close)

    def runtime_factory(workspace_id: UUID) -> AgentRuntime:
        _ensure_default_workspace(workspace_root, workspace_id)
        config = _load_workspace_manifest(workspace_root, workspace_id)
        services = AgentToolServices(
            datasets=config["datasets"],
            ledger=PaperLedger(config["ledger_path"]),
            run_dir=config["run_dir"],
            shariah_reviews=config["shariah_reviews"],
            max_dataset_observations=config["max_dataset_observations"],
        )
        registry = build_agent_tool_registry(services)
        if market_data_client is not None:
            register_market_data_tools(registry, market_data_client)
        return AgentRuntime(provider=provider, tools=registry)

    return runtime_factory
