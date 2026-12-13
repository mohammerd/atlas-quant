import json

import pytest

from atlas_quant.research.run_store import persist_portfolio_experiment_run


def _dataset(instrument_id: str, *, digest_char: str = "a") -> dict[str, object]:
    return {
        "instrument_id": instrument_id,
        "file_name": instrument_id.lower() + ".csv",
        "format": "csv",
        "sha256": digest_char * 64,
        "observations": 5,
        "manifest_status": "missing",
        "data_rights_status": "unverified",
    }


def test_portfolio_run_store_records_independent_dataset_hashes_and_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_CODE_REVISION", "123abc")
    result = {
        "research_only": True,
        "portfolio": {
            "metrics": {
                "total_return": 0.12,
                "max_drawdown": 0.08,
                "periods": 4,
                "total_transaction_cost": 25.0,
            }
        },
    }
    datasets = [
        _dataset("BBB", digest_char="b"),
        _dataset("AAA", digest_char="a"),
    ]

    metadata = persist_portfolio_experiment_run(
        tmp_path / "runs",
        datasets=datasets,
        config={"fee_bps": 5.0, "slippage_bps": 5.0},
        result=result,
    )

    artifact = tmp_path / "runs" / metadata["artifact_file"]
    record = json.loads(artifact.read_text(encoding="utf-8"))
    assert record["schema_version"] == "atlas.portfolio-experiment-run.v1"
    assert record["command"] == "portfolio-backtest"
    assert record["code_revision"] == "123abc"
    assert [item["instrument_id"] for item in record["datasets"]] == ["AAA", "BBB"]
    assert [item["sha256"] for item in record["datasets"]] == ["a" * 64, "b" * 64]
    assert record["summary"]["total_return"] == 0.12
    assert record["config"] == {"fee_bps": 5.0, "slippage_bps": 5.0}
    assert record["run_id"] == metadata["run_id"]
    assert result["run"]["run_id"] == metadata["run_id"]
    assert artifact.read_text(encoding="utf-8").endswith("\n")


@pytest.mark.parametrize(
    ("datasets", "message"),
    [
        ([_dataset("AAA")], "at least two datasets"),
        ([_dataset("AAA"), _dataset("AAA", digest_char="b")], "duplicate instrument"),
        (
            [_dataset("AAA", digest_char="A"), _dataset("BBB")],
            "lowercase SHA-256 hex",
        ),
        (
            [_dataset("AAA"), {**_dataset("BBB"), "format": "json"}],
            "format must be csv or parquet",
        ),
        (
            [_dataset("AAA"), {**_dataset("BBB"), "observations": 2}],
            "at least three observations",
        ),
    ],
)
def test_portfolio_run_store_rejects_invalid_dataset_records(tmp_path, datasets, message):
    with pytest.raises(ValueError, match=message):
        persist_portfolio_experiment_run(
            tmp_path / "runs",
            datasets=datasets,
            config={},
            result={"portfolio": {"metrics": {}}},
        )


def test_portfolio_run_store_rejects_nan_metrics_and_removes_temp_file(tmp_path):
    with pytest.raises(ValueError, match="Out of range float values"):
        persist_portfolio_experiment_run(
            tmp_path / "runs",
            datasets=[_dataset("AAA"), _dataset("BBB", digest_char="b")],
            config={},
            result={"portfolio": {"metrics": {"total_return": float("nan")}}},
        )
    assert list((tmp_path / "runs").glob("*.tmp")) == []
