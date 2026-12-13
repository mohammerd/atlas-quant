import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256

from atlas_quant.cli import _equity_curve_chart_points
from atlas_quant.data.csv_provider import read_bars_with_checksum, write_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.research.backtest import EquityPoint
from atlas_quant.research.run_store import persist_experiment_run


def _bars():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = []
    for index in range(5):
        close = Decimal(100 + index)
        bars.append(
            MarketBar(
                instrument_id="RUN-TEST",
                asset_class=AssetClass.EQUITY,
                venue="TEST_EXCHANGE",
                timestamp=start + timedelta(days=index),
                timeframe="1d",
                open=close,
                high=close * Decimal("1.01"),
                low=close * Decimal("0.99"),
                close=close,
                volume=Decimal("1000"),
                volume_unit="shares",
                currency="USD",
                volume_type=VolumeType.TRADED,
                source="run_store_test",
                adjustment="unadjusted",
            )
        )
    return bars


def test_persist_run_records_dataset_config_metrics_and_provenance(tmp_path):
    dataset = tmp_path / "bars.csv"
    bars = _bars()
    write_bars(dataset, bars)
    report = {
        "research_only": True,
        "data": {"instrument_id": "RUN-TEST", "observations": len(bars)},
        "data_provenance": {
            "status": "missing",
            "manifest_path": str((tmp_path / "private-location" / "bars.manifest.json").resolve()),
        },
        "assumptions": {"fee_bps": 5.0, "slippage_bps": 2.0},
        "strategy": {
            "name": "moving_average_trend",
            "metrics": {
                "total_return": 0.12,
                "annualized_return": 0.22,
                "max_drawdown": 0.08,
                "periods": 4,
            },
        },
        "buy_and_hold_benchmark": {
            "name": "buy_and_hold",
            "metrics": {"total_return": 0.10, "max_drawdown": 0.11},
        },
        "execution_model": "signal_at_close_filled_next_close",
    }

    metadata = persist_experiment_run(
        tmp_path / "runs",
        command="backtest",
        dataset_path=dataset,
        bars=bars,
        dataset_sha256=sha256(dataset.read_bytes()).hexdigest(),
        result=report,
    )

    artifact = tmp_path / "runs" / metadata["artifact_file"]
    record = json.loads(artifact.read_text(encoding="utf-8"))
    assert record["schema_version"] == "atlas.experiment-run.v1"
    assert record["run_id"] == metadata["run_id"]
    assert record["command"] == "backtest"
    assert record["dataset"]["file_name"] == "bars.csv"
    assert record["dataset"]["sha256"] == sha256(dataset.read_bytes()).hexdigest()
    assert record["dataset"]["observations"] == 5
    assert record["dataset"]["manifest_status"] == "missing"
    assert record["result"]["data_provenance"]["manifest_path"] == "bars.manifest.json"
    assert str(tmp_path) not in artifact.read_text(encoding="utf-8")
    assert record["config"] == {"fee_bps": 5.0, "slippage_bps": 2.0}
    assert record["summary"]["total_return"] == 0.12
    assert record["summary"]["benchmark_total_return"] == 0.10
    assert report["run"]["run_id"] == metadata["run_id"]
    assert "100.00" not in artifact.read_text(encoding="utf-8")


def test_paper_simulation_run_summary_is_saved(tmp_path):
    dataset = tmp_path / "bars.csv"
    bars = _bars()
    write_bars(dataset, bars)
    report = {
        "experiment": "paper_simulation_test",
        "paper_only": True,
        "portfolio": {
            "ending_equity": 10125.0,
            "total_return": 0.0125,
            "max_drawdown": 0.02,
            "realized_pnl": 50.0,
            "unrealized_pnl": 75.0,
            "gross_exposure": 500.0,
            "accepted_order_count": 2,
            "rejected_order_count": 1,
            "filled_order_count": 2,
            "fill_count": 2,
        },
    }
    metadata = persist_experiment_run(
        tmp_path / "runs",
        command="paper-simulate",
        dataset_path=dataset,
        bars=bars,
        dataset_sha256=sha256(dataset.read_bytes()).hexdigest(),
        result=report,
    )
    record = json.loads(
        (tmp_path / "runs" / metadata["artifact_file"]).read_text(encoding="utf-8")
    )
    assert record["command"] == "paper-simulate"
    assert record["summary"]["ending_equity"] == 10125.0
    assert record["summary"]["total_return"] == 0.0125
    assert record["summary"]["accepted_orders"] == 2
    assert record["summary"]["rejected_orders"] == 1
    assert record["summary"]["fill_count"] == 2


def test_run_ids_are_unique_and_records_are_immutable_files(tmp_path):
    dataset = tmp_path / "bars.csv"
    bars = _bars()
    write_bars(dataset, bars)

    first = persist_experiment_run(
        tmp_path / "runs",
        command="backtest",
        dataset_path=dataset,
        bars=bars,
        dataset_sha256=sha256(dataset.read_bytes()).hexdigest(),
        result={"strategy": {"metrics": {"total_return": 0.1}}},
    )
    second = persist_experiment_run(
        tmp_path / "runs",
        command="backtest",
        dataset_path=dataset,
        bars=bars,
        dataset_sha256=sha256(dataset.read_bytes()).hexdigest(),
        result={"strategy": {"metrics": {"total_return": 0.2}}},
    )

    assert first["run_id"] != second["run_id"]
    assert (tmp_path / "runs" / first["artifact_file"]).is_file()
    assert (tmp_path / "runs" / second["artifact_file"]).is_file()



def test_run_store_keeps_hash_of_exact_loaded_bytes(tmp_path):
    dataset = tmp_path / "bars.csv"
    bars = _bars()
    write_bars(dataset, bars)
    loaded_bars, loaded_checksum = read_bars_with_checksum(dataset)
    original_bytes = dataset.read_bytes()

    dataset.write_text("changed after parser snapshot", encoding="utf-8")
    metadata = persist_experiment_run(
        tmp_path / "runs",
        command="backtest",
        dataset_path=dataset,
        bars=loaded_bars,
        dataset_sha256=loaded_checksum,
        result={"strategy": {"metrics": {"total_return": 0.1}}},
    )

    artifact = tmp_path / "runs" / metadata["artifact_file"]
    record = json.loads(artifact.read_text(encoding="utf-8"))
    assert loaded_checksum == sha256(original_bytes).hexdigest()
    assert record["dataset"]["sha256"] == loaded_checksum
    assert record["dataset"]["sha256"] != sha256(dataset.read_bytes()).hexdigest()



def test_equity_curve_chart_sample_preserves_endpoints_and_full_path_drawdown():
    equities = (100.0, 110.0, 99.0, 120.0, 108.0)
    points = tuple(
        EquityPoint(
            timestamp=f"2025-01-0{index + 1}T00:00:00+00:00",
            equity=value,
            period_return=0.0,
            position_at_close=1.0,
            traded_weight=0.0,
            transaction_cost=0.0,
        )
        for index, value in enumerate(equities)
    )

    sampled = _equity_curve_chart_points(points, initial_cash=100.0, max_points=3)

    assert [point["timestamp"] for point in sampled] == [
        "2025-01-01T00:00:00+00:00",
        "2025-01-03T00:00:00+00:00",
        "2025-01-05T00:00:00+00:00",
    ]
    assert [point["equity"] for point in sampled] == [100.0, 99.0, 108.0]
    assert [point["drawdown"] for point in sampled] == [0.0, 0.1, 0.1]
    assert len(sampled) <= 3
