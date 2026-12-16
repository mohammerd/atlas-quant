"""End-to-end regression tests for the local data-to-paper replay pipeline."""
from __future__ import annotations

import copy
import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import create_dataset_manifest
from atlas_quant.data.readiness_evidence import US_EQUITY_READINESS_EVIDENCE_SCHEMA
from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.paper.ledger import PaperLedger


START = datetime(2025, 1, 6, tzinfo=UTC)
INSTRUMENT = "XNAS:ATLAS"


def _bars() -> list[MarketBar]:
    prices = (100, 102, 105, 104, 108, 110, 111, 113)
    result: list[MarketBar] = []
    for index, raw_price in enumerate(prices):
        close = Decimal(str(raw_price))
        result.append(MarketBar(
            instrument_id=INSTRUMENT,
            asset_class=AssetClass.EQUITY,
            venue="TEST_FIXTURE_ONLY",
            timestamp=START + timedelta(days=index + 2 * (index // 5)),
            timeframe="1d",
            open=close,
            high=close + Decimal("1"),
            low=close - Decimal("1"),
            close=close,
            volume=Decimal("1000"),
            volume_unit="shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="test_fixture_only",
            adjustment="unadjusted",
        ))
    return result


def _prepare_replay(root: Path) -> tuple[Path, Path, Path, str]:
    root.mkdir(parents=True, exist_ok=True)
    dataset = root / "bars.csv"
    ledger_path = root / "ledger.sqlite3"
    run_dir = root / "runs"
    write_bars(dataset, _bars())

    manifest = create_dataset_manifest(
        dataset,
        _bars(),
        provider="test_fixture_only",
        endpoint="local_fixture",
        retrieved_at=START,
        request_parameters={"symbol": INSTRUMENT, "timeframe": "1d"},
        corporate_action_coverage="complete",
    )

    dates = [bar.timestamp.date().isoformat() for bar in _bars()]
    readiness_evidence = {
        "schema_version": US_EQUITY_READINESS_EVIDENCE_SCHEMA,
        "instrument_reference": {
            "instrument_id": INSTRUMENT,
            "issuer_name": "Atlas Test Issuer",
            "security_type": "common_stock",
            "exchange": "XNAS",
            "currency": "USD",
            "source": "test_reference_master",
            "source_revision": "fixture-v1",
            "retrieved_at": "2026-12-16T00:00:00Z",
        },
        "calendar_coverage": {
            "exchange": "XNAS",
            "coverage_start": "2025-01-01",
            "coverage_end": "2027-01-01",
            "session_dates": dates,
            "source": "test_exchange_calendar",
            "source_revision": "fixture-v1",
            "retrieved_at": "2026-12-16T00:00:00Z",
        },
        "rights_approval": {
            "provider": "test_fixture_only",
            "dataset_sha256": manifest.sha256,
            "reviewer": "TEST FIXTURE ONLY — NOT A RIGHTS REVIEW",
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
            "provider": "test_actions_provider",
            "coverage_start": "2025-01-01",
            "coverage_end": "2027-01-01",
            "retrieved_at": "2026-12-16T00:00:00Z",
            "coverage_status": "complete",
            "events": [],
        },
    }
    readiness_file = root / "readiness-evidence.json"
    readiness_file.write_text(json.dumps(readiness_evidence, indent=2), encoding="utf-8")

    review_file = root / "test-only-reviews.json"
    review_file.write_text(json.dumps({
        INSTRUMENT: {
            "status": "approved",
            "reviewer": "TEST FIXTURE ONLY — NOT AN ADVISER",
            "methodology": "TEST FIXTURE ONLY — NOT A SHARIAH REVIEW",
            "decision_reference": "TEST-ONLY-NOT-APPROVAL-EVIDENCE",
            "reviewed_at": (START - timedelta(days=1)).isoformat(),
            "expires_at": (START + timedelta(days=30)).isoformat(),
            "transaction_scope": "spot",
        }
    }, indent=2), encoding="utf-8")
    return dataset, ledger_path, run_dir, manifest.sha256


def _run_replay(
    monkeypatch,
    capsys,
    *,
    dataset: Path,
    ledger: Path,
    run_dir: Path,
    review_file: Path,
    readiness_file: Path,
    account_id: str,
) -> dict:
    monkeypatch.setattr(sys, "argv", [
        "atlas",
        "research",
        "paper-simulate",
        "--input", str(dataset),
        "--account-id", account_id,
        "--ledger", str(ledger),
        "--strategy", "buy-and-hold",
        "--initial-cash", "10000",
        "--fee-bps", "5",
        "--slippage-bps", "5",
        "--max-order-notional", "1000",
        "--max-instrument-allocation", "0.2",
        "--run-dir", str(run_dir),
        "--shariah-reviews", str(review_file),
        "--readiness-evidence", str(readiness_file),
    ])
    assert main() == 0
    return json.loads(capsys.readouterr().out)


def _read_record(run_dir: Path, result: dict) -> dict:
    artifact = run_dir / result["run_record"]["artifact_file"]
    return json.loads(artifact.read_text(encoding="utf-8"))


def _without_run_metadata(record: dict) -> dict:
    normalized = copy.deepcopy(record)
    normalized.pop("run_id", None)
    normalized.pop("created_at", None)
    normalized["result"].pop("run", None)
    readiness = normalized["result"].get("us_equity_readiness")
    if isinstance(readiness, dict):
        readiness.pop("evaluated_at", None)
    return normalized


def test_manifest_to_paper_ledger_replay_is_traceable_and_reproducible(
    tmp_path,
    monkeypatch,
    capsys,
):
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_dataset, first_ledger, first_runs, first_sha = _prepare_replay(first_root)
    second_dataset, second_ledger, second_runs, second_sha = _prepare_replay(second_root)

    assert first_sha == second_sha
    review_file = first_root / "test-only-reviews.json"
    second_review_file = second_root / "test-only-reviews.json"

    first_result = _run_replay(
        monkeypatch,
        capsys,
        dataset=first_dataset,
        ledger=first_ledger,
        run_dir=first_runs,
        review_file=review_file,
        readiness_file=first_root / "readiness-evidence.json",
        account_id="paper-e2e-replay",
    )
    second_result = _run_replay(
        monkeypatch,
        capsys,
        dataset=second_dataset,
        ledger=second_ledger,
        run_dir=second_runs,
        review_file=second_review_file,
        readiness_file=second_root / "readiness-evidence.json",
        account_id="paper-e2e-replay",
    )

    first_record = _read_record(first_runs, first_result)
    second_record = _read_record(second_runs, second_result)
    persisted = first_record["result"]

    assert first_result["paper_only"] is True
    assert first_result["audit_chain_verified"] is True
    assert persisted["paper_only"] is True
    assert "No live order was sent." in persisted["notice"]

    assert first_record["dataset"]["sha256"] == first_sha
    assert first_record["dataset"]["manifest_status"] == "verified"
    assert first_record["dataset"]["manifest_sha256"] == first_sha
    assert first_record["dataset"]["manifest_provider"] == "test_fixture_only"
    assert first_record["dataset"]["data_rights_status"] == "unverified"
    assert persisted["data_provenance"]["status"] == "verified"

    assert first_record["summary"]["fill_count"] == persisted["portfolio"]["fill_count"]
    assert persisted["portfolio"]["fill_count"] > 0
    assert persisted["audit_chain_verified"] is True
    assert persisted["pretrade_decisions"]
    assert persisted["pretrade_decisions"][0]["allowed"] is True
    assert all(isinstance(decision["allowed"], bool) for decision in persisted["pretrade_decisions"])

    first_paper_ledger = PaperLedger(first_ledger)
    second_paper_ledger = PaperLedger(second_ledger)
    assert first_paper_ledger.verify_audit_chain("paper-e2e-replay") is True
    assert second_paper_ledger.verify_audit_chain("paper-e2e-replay") is True
    assert len(first_paper_ledger.get_fills("paper-e2e-replay")) == persisted["portfolio"]["fill_count"]
    assert len(second_paper_ledger.get_fills("paper-e2e-replay")) == persisted["portfolio"]["fill_count"]

    assert _without_run_metadata(first_record) == _without_run_metadata(second_record)
