import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant import cli
from atlas_quant.models import AssetClass, MarketBar, VolumeType


START = datetime(2026, 1, 5, tzinfo=UTC)


def make_bars(count: int) -> list[MarketBar]:
    bars = []
    for index in range(count):
        close = Decimal(100 + index)
        bars.append(MarketBar(
            instrument_id="TEST-EQUITY",
            asset_class=AssetClass.EQUITY,
            venue="ALPHAVANTAGE_DATA",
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
            source="alpha_vantage_time_series_daily",
            adjustment="unadjusted",
        ))
    return bars


def test_observe_equity_cli_uses_environment_key_without_recording_it(
    tmp_path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", "API-KEY-MUST-NOT-BE-RECORDED")
    snapshots = iter([make_bars(3), make_bars(4), make_bars(5)])
    calls: list[tuple[str, str, str, str]] = []

    def fetch(symbol, *, currency, api_key, outputsize):
        calls.append((symbol, currency, api_key, outputsize))
        return next(snapshots)

    monkeypatch.setattr(cli, "fetch_alpha_vantage_equity_daily", fetch)
    monkeypatch.setattr("atlas_quant.paper.observation.time.sleep", lambda _: None)
    monkeypatch.setattr(sys, "argv", [
        "atlas",
        "research",
        "observe-equity",
        "--symbol", "TEST",
        "--currency", "USD",
        "--polls", "3",
        "--interval-seconds", "300",
        "--session-id", "cli-equity-session",
        "--output-dir", str(tmp_path),
    ])

    assert cli.main() == 0
    payload = json.loads(capsys.readouterr().out)
    record = tmp_path / "cli-equity-session.jsonl"

    assert payload["instrument_id"] == "TEST"
    assert payload["strategy"] == "moving_average_trend"
    assert payload["status"] == "forward_bars_confirmed"
    assert payload["forward_bars_confirmed"] == 1
    assert payload["hash_chain_verified"] is True
    assert payload["execution"] == "none"
    assert payload["orders_created"] == 0
    assert payload["shariah_review"] == "not_evaluated"
    assert payload["data_rights"] == "unverified"
    assert payload["provider_adjustment"] == "unadjusted"
    assert calls == [
        ("TEST", "USD", "API-KEY-MUST-NOT-BE-RECORDED", "compact")
    ] * 3
    assert "API-KEY-MUST-NOT-BE-RECORDED" not in record.read_text(encoding="utf-8")

    monkeypatch.setattr(sys, "argv", [
        "atlas",
        "research",
        "verify-observation",
        "--input", str(record),
    ])
    assert cli.main() == 0
    verification = json.loads(capsys.readouterr().out)
    assert verification["valid"] is True
    assert verification["event_count"] > 0


def test_verify_observation_cli_returns_nonzero_for_tampered_input(
    tmp_path,
    monkeypatch,
    capsys,
) -> None:
    record = tmp_path / "tampered.jsonl"
    record.write_text('{"not":"an Atlas observation"}\\n', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "atlas",
        "research",
        "verify-observation",
        "--input", str(record),
    ])

    assert cli.main() == 2
    verification = json.loads(capsys.readouterr().out)
    assert verification["valid"] is False


def test_observe_equity_cli_requires_key_before_creating_a_session(
    tmp_path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.delenv("ALPHAVANTAGE_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", [
        "atlas",
        "research",
        "observe-equity",
        "--symbol", "TEST",
        "--currency", "USD",
        "--session-id", "no-key",
        "--output-dir", str(tmp_path),
    ])

    assert cli.main() == 2
    assert "ALPHAVANTAGE_API_KEY is required" in capsys.readouterr().err
    assert not (tmp_path / "no-key.jsonl").exists()
