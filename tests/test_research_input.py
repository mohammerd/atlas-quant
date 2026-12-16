from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json

import pytest

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import create_dataset_manifest
from atlas_quant.data.parquet_store import write_bars_parquet
from atlas_quant.data.research_input import load_research_input
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def _bars(*, asset_class: AssetClass = AssetClass.EQUITY) -> list[MarketBar]:
    prices = (100, 102, 101, 105, 103, 108, 110, 109)
    start = datetime(2025, 1, 1, tzinfo=UTC)
    is_equity = asset_class is AssetClass.EQUITY
    result: list[MarketBar] = []
    for index, price in enumerate(prices):
        close = Decimal(price)
        result.append(MarketBar(
            instrument_id="PARQUET-RESEARCH-TEST" if is_equity else "BTC/USD",
            asset_class=asset_class,
            venue="TEST_EXCHANGE" if is_equity else "TEST_SPOT",
            timestamp=start + timedelta(days=index),
            timeframe="1d",
            open=close,
            high=close + Decimal("1"),
            low=close - Decimal("1"),
            close=close,
            volume=Decimal("1000"),
            volume_unit="shares" if is_equity else "BTC",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="test_fixture_only",
            adjustment="split_adjusted_test_fixture",
        ))
    return result


def test_csv_loader_verifies_sidecar_manifest_and_returns_file_hash(tmp_path):
    source = tmp_path / "bars.csv"
    bars = _bars()
    write_bars(source, bars)
    manifest = create_dataset_manifest(
        source,
        bars,
        provider="test_provider",
        endpoint="not_recorded",
    )

    loaded, digest, provenance = load_research_input(source)

    assert loaded == bars
    assert digest == manifest.sha256
    assert provenance["status"] == "verified"
    assert provenance["dataset_format"] == "csv"
    assert provenance["data_rights_status"] == "unverified"


def test_parquet_loader_does_not_promote_embedded_manifest_claim_to_verified(tmp_path):
    source = tmp_path / "bars.parquet"
    write_bars_parquet(
        source,
        _bars(),
        metadata={
            "source_csv_sha256": "a" * 64,
            "source_manifest_status": "verified",
            "source_manifest_sha256": "b" * 64,
            "source_provider": "test_provider",
            "source_data_rights_status": "unverified",
        },
    )

    loaded, digest, provenance = load_research_input(source)

    assert loaded == _bars()
    assert len(digest) == 64
    assert provenance["status"] == "missing"
    assert provenance["dataset_format"] == "parquet"
    assert provenance["dataset_sha256"] == digest
    assert provenance["embedded_source_manifest_status_claim"] == "verified"
    assert provenance["embedded_source_csv_sha256"] == "a" * 64
    assert "not a signed" in provenance["warning"]


def test_loader_rejects_unsupported_extensions(tmp_path):
    source = tmp_path / "bars.json"
    source.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="canonical .csv or Atlas .parquet"):
        load_research_input(source)


def test_research_backtest_accepts_parquet_and_matches_csv_metrics(
    tmp_path,
    monkeypatch,
    capsys,
):
    bars = _bars()
    csv_path = tmp_path / "bars.csv"
    parquet_path = tmp_path / "bars.parquet"
    write_bars(csv_path, bars)
    write_bars_parquet(parquet_path, bars)

    csv_run_dir = tmp_path / "csv-runs"
    parquet_run_dir = tmp_path / "parquet-runs"
    monkeypatch.setattr(
        "sys.argv",
        [
            "atlas", "research", "backtest", "--input", str(csv_path),
            "--fast-window", "2", "--slow-window", "3",
            "--run-dir", str(csv_run_dir),
        ],
    )
    assert main() == 0
    csv_result = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        "sys.argv",
        [
            "atlas", "research", "backtest", "--input", str(parquet_path),
            "--fast-window", "2", "--slow-window", "3",
            "--run-dir", str(parquet_run_dir),
        ],
    )
    assert main() == 0
    parquet_result = json.loads(capsys.readouterr().out)

    assert csv_result["strategy"]["metrics"] == parquet_result["strategy"]["metrics"]
    assert (
        csv_result["buy_and_hold_benchmark"]["metrics"]
        == parquet_result["buy_and_hold_benchmark"]["metrics"]
    )
    run_files = list(parquet_run_dir.glob("*.json"))
    assert len(run_files) == 1
    run_record = json.loads(run_files[0].read_text(encoding="utf-8"))
    assert run_record["dataset"]["format"] == "parquet"
    assert run_record["dataset"]["manifest_status"] == "missing"
    assert (
        run_record["dataset"]["embedded_source_manifest_status_claim"]
        == "missing"
    )


def test_us_equity_paper_simulation_blocks_parquet_without_readiness_binding(
    tmp_path,
    monkeypatch,
    capsys,
):
    parquet_path = tmp_path / "bars.parquet"
    write_bars_parquet(parquet_path, _bars())

    monkeypatch.setattr(
        "sys.argv",
        [
            "atlas", "research", "paper-simulate",
            "--input", str(parquet_path),
            "--account-id", "equity-parquet-paper-test",
        ],
    )

    assert main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["paper_simulation_started"] is False
    assert result["blocking_reasons"][0]["code"] == "us_equity_csv_required"


def test_paper_simulation_accepts_parquet_for_cash_funded_crypto_spot_without_review(
    tmp_path,
    monkeypatch,
    capsys,
):
    parquet_path = tmp_path / "btc.parquet"
    write_bars_parquet(parquet_path, _bars(asset_class=AssetClass.CRYPTO))
    ledger_path = tmp_path / "crypto-paper.sqlite3"
    run_dir = tmp_path / "crypto-paper-runs"

    monkeypatch.setattr(
        "sys.argv",
        [
            "atlas", "research", "paper-simulate",
            "--input", str(parquet_path),
            "--account-id", "parquet-crypto-paper-test",
            "--strategy", "buy-and-hold",
            "--ledger", str(ledger_path),
            "--run-dir", str(run_dir),
        ],
    )

    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["paper_only"] is True
    assert result["audit_chain_verified"] is True
    assert result["portfolio"]["filled_order_count"] > 0
    assert result["portfolio"]["accepted_order_count"] > 0

    run_files = list(run_dir.glob("*.json"))
    assert len(run_files) == 1
    record = json.loads(run_files[0].read_text(encoding="utf-8"))
    assert record["dataset"]["format"] == "parquet"
    assert record["result"]["data"]["asset_class"] == "crypto"
    assert record["result"]["data_provenance"]["status"] == "missing"


def test_data_validate_command_accepts_parquet(tmp_path, monkeypatch, capsys):
    parquet_path = tmp_path / "bars.parquet"
    write_bars_parquet(parquet_path, _bars())

    monkeypatch.setattr(
        "sys.argv",
        ["atlas", "data", "validate", "--input", str(parquet_path)],
    )

    assert main() == 0
    output = capsys.readouterr().out
    assert "Rows: 8; valid: 8; issues: 0" in output
