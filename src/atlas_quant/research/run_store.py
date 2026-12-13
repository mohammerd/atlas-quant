"""Immutable local experiment-run artefacts for reproducible research records."""
from __future__ import annotations

from datetime import UTC, datetime
from copy import deepcopy
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

RUN_SCHEMA = "atlas.experiment-run.v1"


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _run_summary(command: str, result: dict[str, Any]) -> dict[str, object]:
    if command == "backtest":
        strategy = _mapping(_mapping(result.get("strategy")).get("metrics"))
        benchmark = _mapping(_mapping(result.get("buy_and_hold_benchmark")).get("metrics"))
        keys = (
            "total_return",
            "annualized_return",
            "annualized_volatility",
            "zero_hurdle_sharpe",
            "max_drawdown",
            "total_turnover",
            "average_exposure",
            "total_transaction_cost",
            "periods",
        )
        summary: dict[str, object] = {
            key: strategy.get(key) for key in keys if key in strategy
        }
        summary.update({
            "benchmark_total_return": benchmark.get("total_return"),
            "benchmark_max_drawdown": benchmark.get("max_drawdown"),
        })
        return summary

    if command == "paper-simulate":
        portfolio = _mapping(result.get("portfolio"))
        return {
            "ending_equity": portfolio.get("ending_equity"),
            "total_return": portfolio.get("total_return"),
            "max_drawdown": portfolio.get("max_drawdown"),
            "realized_pnl": portfolio.get("realized_pnl"),
            "unrealized_pnl": portfolio.get("unrealized_pnl"),
            "gross_exposure": portfolio.get("gross_exposure"),
            "accepted_orders": portfolio.get("accepted_order_count"),
            "rejected_orders": portfolio.get("rejected_order_count"),
            "filled_orders": portfolio.get("filled_order_count"),
            "fill_count": portfolio.get("fill_count"),
        }

    if command == "train-lightgbm":
        model = _mapping(_mapping(result.get("test_metrics")).get("lightgbm"))
        baseline = _mapping(_mapping(result.get("test_metrics")).get("majority_class_baseline"))
        keys = ("accuracy_at_0_5", "log_loss", "brier_score", "positive_rate", "predicted_up_rate")
        summary = {key: model.get(key) for key in keys if key in model}
        summary["baseline_accuracy"] = baseline.get("accuracy")
        summary["baseline_log_loss"] = baseline.get("log_loss")
        return summary

    evaluation = _mapping(result.get("evaluation"))
    model = _mapping(_mapping(result.get("out_of_sample_metrics")).get("lightgbm"))
    baseline = _mapping(_mapping(result.get("out_of_sample_metrics")).get("training_rate_baseline"))
    keys = ("accuracy_at_0_5", "log_loss", "brier_score", "positive_rate", "predicted_up_rate")
    summary = {key: model.get(key) for key in keys if key in model}
    summary.update({
        "fold_count": evaluation.get("fold_count"),
        "out_of_sample_samples": evaluation.get("out_of_sample_samples"),
        "baseline_accuracy": baseline.get("accuracy_at_0_5"),
        "baseline_log_loss": baseline.get("log_loss"),
    })
    return summary


def persist_experiment_run(
    run_dir: str | Path,
    *,
    command: str,
    dataset_path: str | Path,
    bars: list[Any],
    dataset_sha256: str,
    result: dict[str, Any],
) -> dict[str, str]:
    """Persist one completed research report without storing raw input observations."""
    if command not in {"backtest", "train-lightgbm", "walk-forward-lightgbm", "paper-simulate"}:
        raise ValueError("unsupported experiment command")
    if not bars:
        raise ValueError("cannot persist an experiment without dataset observations")
    if len(dataset_sha256) != 64 or any(char not in "0123456789abcdef" for char in dataset_sha256):
        raise ValueError("dataset_sha256 must be a lowercase SHA-256 hex digest")

    input_path = Path(dataset_path)
    if not input_path.is_file():
        raise FileNotFoundError(f"experiment dataset does not exist: {input_path}")

    now = datetime.now(UTC)
    created_at = now.isoformat().replace("+00:00", "Z")
    run_id = now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:12]
    artifact_name = f"{run_id}.json"
    destination = Path(run_dir).expanduser() / artifact_name
    temporary = destination.with_name(destination.name + ".tmp")

    data = _mapping(result.get("data"))
    provenance = _mapping(result.get("data_provenance"))
    first_bar = bars[0]
    last_bar = bars[-1]
    dataset = {
        "file_name": input_path.name,
        "format": str(provenance.get("dataset_format", input_path.suffix.lstrip(".").casefold())),
        "sha256": dataset_sha256,
        "observations": len(bars),
        "embedded_source_csv_sha256": provenance.get("embedded_source_csv_sha256"),
        "embedded_source_manifest_status_claim": provenance.get(
            "embedded_source_manifest_status_claim"
        ),
        "embedded_source_manifest_sha256_claim": provenance.get(
            "embedded_source_manifest_sha256_claim"
        ),
        "embedded_source_provider_claim": provenance.get(
            "embedded_source_provider_claim"
        ),
        "embedded_data_rights_status_claim": provenance.get(
            "embedded_data_rights_status_claim"
        ),
        "instrument_id": getattr(first_bar, "instrument_id", data.get("instrument_id")),
        "asset_class": getattr(getattr(first_bar, "asset_class", None), "value", data.get("asset_class")),
        "venue": getattr(first_bar, "venue", data.get("venue")),
        "timeframe": getattr(first_bar, "timeframe", data.get("timeframe")),
        "currency": getattr(first_bar, "currency", data.get("currency")),
        "source": getattr(first_bar, "source", data.get("source")),
        "adjustment": getattr(first_bar, "adjustment", data.get("adjustment")),
        "start_timestamp": first_bar.timestamp.isoformat(),
        "end_timestamp": last_bar.timestamp.isoformat(),
        "manifest_status": provenance.get("status", "missing"),
        "manifest_sha256": provenance.get("sha256"),
        "manifest_provider": provenance.get("provider"),
        "data_rights_status": provenance.get("data_rights_status", "unverified"),
    }
    experiment_name = (
        result.get("experiment")
        or _mapping(result.get("strategy")).get("name")
        or command
    )
    config = result.get("assumptions", result.get("config", {}))
    revision = (
        os.environ.get("ATLAS_CODE_REVISION")
        or os.environ.get("GITHUB_SHA")
    )

    result["run"] = {
        "run_id": run_id,
        "created_at": created_at,
        "artifact_file": artifact_name,
    }
    stored_result = deepcopy(result)
    stored_provenance = _mapping(stored_result.get("data_provenance"))
    if isinstance(stored_provenance.get("manifest_path"), str):
        stored_provenance["manifest_path"] = Path(
            stored_provenance["manifest_path"]
        ).name
    record = {
        "schema_version": RUN_SCHEMA,
        "run_id": run_id,
        "created_at": created_at,
        "command": command,
        "experiment": experiment_name,
        "status": "completed",
        "code_revision": revision,
        "dataset": dataset,
        "config": config,
        "summary": _run_summary(command, stored_result),
        "result": stored_result,
    }

    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        encoded = json.dumps(record, indent=2, sort_keys=True, allow_nan=False) + "\n"
        temporary.write_text(encoded, encoding="utf-8")
        temporary.replace(destination)
    except (OSError, TypeError, ValueError):
        temporary.unlink(missing_ok=True)
        raise

    return {
        "run_id": run_id,
        "created_at": created_at,
        "artifact_file": artifact_name,
    }



def persist_portfolio_experiment_run(
    run_dir: str | Path,
    *,
    datasets: list[dict[str, Any]],
    config: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, str]:
    """Persist a multi-dataset portfolio replay without storing raw observations."""
    if len(datasets) < 2:
        raise ValueError("portfolio experiment records require at least two datasets")

    safe_datasets: list[dict[str, Any]] = []
    seen_instruments: set[str] = set()
    for dataset in datasets:
        instrument_id = dataset.get("instrument_id")
        digest = dataset.get("sha256")
        if not isinstance(instrument_id, str) or not instrument_id.strip():
            raise ValueError("each portfolio dataset requires an instrument_id")
        if instrument_id in seen_instruments:
            raise ValueError("portfolio experiment contains duplicate instrument identifiers")
        seen_instruments.add(instrument_id)
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
        ):
            raise ValueError(f"{instrument_id}: sha256 must be lowercase SHA-256 hex")
        observations = dataset.get("observations")
        if not isinstance(observations, int) or observations < 3:
            raise ValueError(f"{instrument_id}: at least three observations must be recorded")
        file_name = dataset.get("file_name")
        data_format = dataset.get("format")
        if not isinstance(file_name, str) or not file_name:
            raise ValueError(f"{instrument_id}: dataset file_name is required")
        if data_format not in {"csv", "parquet"}:
            raise ValueError(f"{instrument_id}: dataset format must be csv or parquet")
        safe_datasets.append(deepcopy(dataset))

    safe_datasets.sort(key=lambda item: str(item["instrument_id"]))
    now = datetime.now(UTC)
    created_at = now.isoformat().replace("+00:00", "Z")
    run_id = now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:12]
    artifact_name = f"{run_id}.json"
    destination = Path(run_dir).expanduser() / artifact_name
    temporary = destination.with_name(destination.name + ".tmp")

    result["run"] = {
        "run_id": run_id,
        "created_at": created_at,
        "artifact_file": artifact_name,
    }
    stored_result = deepcopy(result)
    portfolio = _mapping(stored_result.get("portfolio"))
    metrics = _mapping(portfolio.get("metrics"))
    revision = (
        os.environ.get("ATLAS_CODE_REVISION")
        or os.environ.get("GITHUB_SHA")
    )
    record = {
        "schema_version": "atlas.portfolio-experiment-run.v1",
        "run_id": run_id,
        "created_at": created_at,
        "command": "portfolio-backtest",
        "status": "completed",
        "code_revision": revision,
        "datasets": safe_datasets,
        "config": deepcopy(config),
        "summary": deepcopy(metrics),
        "result": stored_result,
    }

    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        encoded = json.dumps(record, indent=2, sort_keys=True, allow_nan=False) + "\n"
        temporary.write_text(encoded, encoding="utf-8")
        temporary.replace(destination)
    except (OSError, TypeError, ValueError):
        temporary.unlink(missing_ok=True)
        raise

    return {
        "run_id": run_id,
        "created_at": created_at,
        "artifact_file": artifact_name,
    }
