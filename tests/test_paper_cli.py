import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import create_dataset_manifest
from atlas_quant.data.readiness_evidence import US_EQUITY_READINESS_EVIDENCE_SCHEMA
from atlas_quant.models import AssetClass, MarketBar, VolumeType


START = datetime(2025, 1, 6, tzinfo=UTC)
INSTRUMENT = "XNAS:TEST"


def make_bars():
    prices = [100, 102, 105, 104, 108]
    bars = []
    for index, raw_price in enumerate(prices):
        close = Decimal(str(raw_price))
        bars.append(MarketBar(
            instrument_id=INSTRUMENT,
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
            adjustment="unadjusted",
        ))
    return bars


def _write_readiness_evidence(dataset, bars, tmp_path):
    manifest = create_dataset_manifest(
        dataset,
        bars,
        provider="test_provider",
        endpoint="https://provider.example/daily",
        retrieved_at=datetime(2026, 12, 16, 0, 0, tzinfo=UTC),
        request_parameters={"symbol": "TEST"},
        corporate_action_coverage="complete",
    )
    dates = [bar.timestamp.date().isoformat() for bar in bars]
    evidence = {
        "schema_version": US_EQUITY_READINESS_EVIDENCE_SCHEMA,
        "instrument_reference": {
            "instrument_id": INSTRUMENT,
            "issuer_name": "Test Issuer",
            "security_type": "common_stock",
            "exchange": "XNAS",
            "currency": "USD",
            "source": "test_reference_master",
            "source_revision": "v1",
            "retrieved_at": "2026-12-16T00:00:00Z",
        },
        "calendar_coverage": {
            "exchange": "XNAS",
            "coverage_start": "2025-01-01",
            "coverage_end": "2027-01-01",
            "session_dates": dates,
            "source": "test_exchange_calendar",
            "source_revision": "fixture",
            "retrieved_at": "2026-12-16T00:00:00Z",
        },
        "rights_approval": {
            "provider": "test_provider",
            "dataset_sha256": manifest.sha256,
            "reviewer": "TEST FIXTURE ONLY",
            "decision_reference": "TEST-ONLY-NOT-LICENCE-APPROVAL",
            "permitted_uses": [
                "private_storage",
                "internal_research",
                "derived_analytics",
            ],
            "effective_at": "2026-12-01T00:00:00Z",
            "expires_at": "2027-01-01T00:00:00Z",
        },
        "corporate_actions": {
            "instrument_id": INSTRUMENT,
            "provider": "test_actions",
            "coverage_start": "2025-01-01",
            "coverage_end": "2027-01-01",
            "retrieved_at": "2026-12-16T00:00:00Z",
            "coverage_status": "complete",
            "events": [],
        },
    }
    path = tmp_path / "readiness-evidence.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    return path


def _run(monkeypatch, capsys, tmp_path, *, review_file=None):
    dataset = tmp_path / "bars.csv"
    bars = make_bars()
    write_bars(dataset, bars)
    readiness_file = _write_readiness_evidence(dataset, bars, tmp_path)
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
        "--readiness-evidence", str(readiness_file),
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
        INSTRUMENT: {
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


def test_equity_paper_simulation_requires_readiness_evidence(
    tmp_path, monkeypatch, capsys
):
    dataset = tmp_path / "bars.csv"
    write_bars(dataset, make_bars())
    monkeypatch.setattr(sys, "argv", [
        "atlas", "research", "paper-simulate",
        "--input", str(dataset),
        "--account-id", "paper-without-readiness",
    ])
    assert main() == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["paper_simulation_started"] is False
    assert payload["blocking_reasons"][0]["code"] == (
        "us_equity_readiness_evidence_missing"
    )


def test_paper_simulation_cli_rejects_naive_review_timestamps(
    tmp_path, monkeypatch, capsys
):
    dataset = tmp_path / "bars.csv"
    write_bars(dataset, make_bars())
    bars = make_bars()
    readiness_file = _write_readiness_evidence(dataset, bars, tmp_path)
    review_file = tmp_path / "bad-reviews.json"
    review_file.write_text(json.dumps({
        INSTRUMENT: {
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
        "--readiness-evidence", str(readiness_file),
    ])
    assert main() == 2
    assert "timezone-aware" in capsys.readouterr().err
