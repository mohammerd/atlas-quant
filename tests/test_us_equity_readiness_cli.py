import json
from datetime import UTC, date, datetime
from decimal import Decimal

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import create_dataset_manifest
from atlas_quant.data.readiness_evidence import US_EQUITY_READINESS_EVIDENCE_SCHEMA
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def _bars(bar_dates=(date(2025, 1, 2), date(2025, 1, 3))):
    values = []
    for bar_date, close in zip(bar_dates, (Decimal("100"), Decimal("101")), strict=True):
        values.append(MarketBar(
            instrument_id="XNAS:AAPL",
            asset_class=AssetClass.EQUITY,
            venue="test_daily_feed",
            timestamp=datetime(bar_date.year, bar_date.month, bar_date.day, tzinfo=UTC),
            timeframe="1d",
            open=close,
            high=close + Decimal("1"),
            low=close - Decimal("1"),
            close=close,
            volume=Decimal("100000"),
            volume_unit="shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="test_daily_feed",
            adjustment="unadjusted",
        ))
    return values


def _evidence(dataset_sha256, *, session_dates=None):
    return {
        "schema_version": US_EQUITY_READINESS_EVIDENCE_SCHEMA,
        "instrument_reference": {
            "instrument_id": "XNAS:AAPL",
            "issuer_name": "Apple Inc.",
            "security_type": "common_stock",
            "exchange": "XNAS",
            "currency": "USD",
            "source": "test_reference_master",
            "source_revision": "v1",
            "retrieved_at": "2026-12-15T12:00:00Z",
        },
        "calendar_coverage": {
            "exchange": "XNAS",
            "coverage_start": "2024-01-01",
            "coverage_end": "2026-12-31",
            "session_dates": session_dates or ["2025-01-02", "2025-01-03"],
            "source": "test_exchange_calendar",
            "source_revision": "2026.12",
            "retrieved_at": "2026-12-15T12:00:00Z",
        },
        "rights_approval": {
            "provider": "test_provider",
            "dataset_sha256": dataset_sha256,
            "reviewer": "Test rights reviewer",
            "decision_reference": "test-licence-review-1",
            "permitted_uses": [
                "private_storage",
                "internal_research",
                "derived_analytics",
            ],
            "effective_at": "2026-12-01T00:00:00Z",
            "expires_at": "2027-01-01T00:00:00Z",
        },
        "corporate_actions": {
            "instrument_id": "XNAS:AAPL",
            "provider": "test_actions_provider",
            "coverage_start": "2024-01-01",
            "coverage_end": "2026-12-31",
            "retrieved_at": "2026-12-15T12:00:00Z",
            "coverage_status": "complete",
            "events": [],
        },
    }


def _prepare_dataset(tmp_path, *, bar_dates=None):
    input_path = tmp_path / "aapl.csv"
    bars = _bars() if bar_dates is None else _bars(bar_dates)
    write_bars(input_path, bars)
    manifest = create_dataset_manifest(
        input_path,
        bars,
        provider="test_provider",
        endpoint="https://provider.example/daily",
        retrieved_at=datetime(2026, 12, 15, 11, tzinfo=UTC),
        request_parameters={"symbol": "AAPL"},
        corporate_action_coverage="complete",
    )
    return input_path, manifest


def _write_evidence(tmp_path, evidence):
    evidence_path = tmp_path / "readiness.json"
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    return evidence_path


def test_check_us_equity_readiness_cli_passes_verified_dataset(tmp_path, monkeypatch, capsys):
    input_path, manifest = _prepare_dataset(tmp_path)
    evidence_path = _write_evidence(tmp_path, _evidence(manifest.sha256))
    monkeypatch.setattr("sys.argv", [
        "atlas", "data", "check-us-equity-readiness",
        "--input", str(input_path),
        "--evidence", str(evidence_path),
        "--as-of", "2026-12-15T12:00:00Z",
    ])

    assert main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ready_for_internal_research"] is True
    assert payload["blocking_reasons"] == []
    assert payload["dataset_file_sha256"] == manifest.sha256
    assert payload["notice"].startswith("A passing report is limited")


def test_check_us_equity_readiness_cli_blocks_missing_market_session(
    tmp_path, monkeypatch, capsys
):
    input_path, manifest = _prepare_dataset(
        tmp_path,
        bar_dates=(date(2025, 1, 2), date(2025, 1, 6)),
    )
    evidence_path = _write_evidence(
        tmp_path,
        _evidence(
            manifest.sha256,
            session_dates=["2025-01-02", "2025-01-03", "2025-01-06"],
        ),
    )
    monkeypatch.setattr("sys.argv", [
        "atlas", "data", "check-us-equity-readiness",
        "--input", str(input_path),
        "--evidence", str(evidence_path),
    ])

    assert main() == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ready_for_internal_research"] is False
    assert "market_data_sessions_missing" in {
        issue["code"] for issue in payload["blocking_reasons"]
    }


def test_check_us_equity_readiness_cli_blocks_tampered_csv(
    tmp_path, monkeypatch, capsys
):
    input_path, manifest = _prepare_dataset(tmp_path)
    original = input_path.read_text(encoding="utf-8")
    input_path.write_text(original.replace(",100,", ",100.5,", 1), encoding="utf-8")
    evidence_path = _write_evidence(tmp_path, _evidence(manifest.sha256))
    monkeypatch.setattr("sys.argv", [
        "atlas", "data", "check-us-equity-readiness",
        "--input", str(input_path),
        "--evidence", str(evidence_path),
    ])

    assert main() == 1
    payload = json.loads(capsys.readouterr().out)
    codes = {issue["code"] for issue in payload["blocking_reasons"]}
    assert "dataset_manifest_not_verified" in codes
    assert payload["manifest_verification_error"]


def test_check_us_equity_readiness_cli_rejects_unknown_evidence_fields(
    tmp_path, monkeypatch, capsys
):
    input_path, manifest = _prepare_dataset(tmp_path)
    evidence = _evidence(manifest.sha256)
    evidence["approved"] = True
    evidence_path = _write_evidence(tmp_path, evidence)
    monkeypatch.setattr("sys.argv", [
        "atlas", "data", "check-us-equity-readiness",
        "--input", str(input_path),
        "--evidence", str(evidence_path),
    ])

    assert main() == 2
    assert "fields mismatch" in capsys.readouterr().err


def test_check_us_equity_readiness_cli_requires_csv_input(
    tmp_path, monkeypatch, capsys
):
    input_path = tmp_path / "aapl.parquet"
    input_path.write_text("not a parquet file", encoding="utf-8")
    evidence_path = _write_evidence(tmp_path, _evidence("a" * 64))
    monkeypatch.setattr("sys.argv", [
        "atlas", "data", "check-us-equity-readiness",
        "--input", str(input_path),
        "--evidence", str(evidence_path),
    ])

    assert main() == 2
    assert "requires a canonical CSV" in capsys.readouterr().err
