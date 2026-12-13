import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType


START = datetime(2025, 1, 1, tzinfo=UTC)


def make_bars():
    prices = [100, 102, 105, 104, 108]
    bars = []
    for index, raw_price in enumerate(prices):
        close = Decimal(str(raw_price))
        bars.append(MarketBar(
            instrument_id="CLI-PAPER",
            asset_class=AssetClass.EQUITY,
            venue="TEST_EXCHANGE",
            timestamp=START + timedelta(days=index),
            timeframe="1d",
            open=close,
            high=close + Decimal("1"),
            low=close - Decimal("1"),
            close=close,
            volume=Decimal("1000"),
            volume_unit="shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="paper_cli_test_fixture",
            adjustment="split_adjusted_test_fixture",
        ))
    return bars


def _run(monkeypatch, capsys, tmp_path, *, review_file=None):
    dataset = tmp_path / "bars.csv"
    write_bars(dataset, make_bars())
    args = [
        "atlas", "research", "paper-simulate",
        "--input", str(dataset),
        "--account-id", "paper-cli-test",
        "--ledger", str(tmp_path / "ledger.sqlite3"),
        "--strategy", "buy-and-hold",
        "--initial-cash", "10000",
        "--fee-bps", "5",
        "--slippage-bps", "5",
        "--max-order-notional", "1000",
        "--max-instrument-allocation", "0.2",
        "--run-dir", str(tmp_path / "runs"),
    ]
    if review_file is not None:
        args.extend(["--shariah-reviews", str(review_file)])
    monkeypatch.setattr(sys, "argv", args)
    assert main() == 0
    return json.loads(capsys.readouterr().out)


def test_paper_simulation_cli_fails_closed_without_shariah_review(
    tmp_path, monkeypatch, capsys
):
    result = _run(monkeypatch, capsys, tmp_path)

    assert result["paper_only"] is True
    assert result["audit_chain_verified"] is True
    assert result["portfolio"]["accepted_order_count"] == 0
    assert result["portfolio"]["rejected_order_count"] > 0
    assert result["portfolio"]["fill_count"] == 0
    artifact = tmp_path / "runs" / result["run_record"]["artifact_file"]
    record = json.loads(artifact.read_text(encoding="utf-8"))
    assert record["command"] == "paper-simulate"
    assert record["dataset"]["sha256"]
    assert record["summary"]["rejected_orders"] > 0
    assert record["result"]["paper_only"] is True


def test_paper_simulation_cli_uses_explicit_review_and_records_paper_fills(
    tmp_path, monkeypatch, capsys
):
    review_file = tmp_path / "reviews.json"
    review_file.write_text(json.dumps({
        "CLI-PAPER": {
            "status": "approved",
            "reviewer": "Test fixture reviewer",
            "methodology": "Test fixture methodology",
            "decision_reference": "TEST-REVIEW-ONLY",
            "reviewed_at": (START - timedelta(days=1)).isoformat(),
            "expires_at": (START + timedelta(days=30)).isoformat(),
            "transaction_scope": "spot",
        }
    }), encoding="utf-8")

    result = _run(monkeypatch, capsys, tmp_path, review_file=review_file)

    assert result["paper_only"] is True
    assert result["portfolio"]["accepted_order_count"] > 0
    assert result["portfolio"]["fill_count"] > 0
    assert result["audit_chain_verified"] is True
    artifact = tmp_path / "runs" / result["run_record"]["artifact_file"]
    record = json.loads(artifact.read_text(encoding="utf-8"))
    assert record["result"]["pretrade_decisions"][0]["allowed"] is True
    assert record["result"]["fills"][0]["side"] == "buy"
    assert record["result"]["final_snapshot"]["positions"]


def test_paper_simulation_cli_rejects_naive_review_timestamps(
    tmp_path, monkeypatch, capsys
):
    dataset = tmp_path / "bars.csv"
    write_bars(dataset, make_bars())
    review_file = tmp_path / "bad-reviews.json"
    review_file.write_text(json.dumps({
        "CLI-PAPER": {
            "status": "approved",
            "reviewer": "Test",
            "methodology": "Test",
            "decision_reference": "TEST",
            "reviewed_at": "2025-01-01T00:00:00",
            "expires_at": "2025-02-01T00:00:00",
        }
    }), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "atlas", "research", "paper-simulate",
        "--input", str(dataset),
        "--account-id", "paper-bad-review",
        "--shariah-reviews", str(review_file),
    ])
    assert main() == 2
    assert "timezone-aware" in capsys.readouterr().err
