import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.cli import _portfolio_equity_curve_points, main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.parquet_store import write_bars_parquet
from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.research.portfolio import PortfolioEquityPoint


def make_bars(instrument_id: str, prices: list[float]) -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    bars = []
    for index, price in enumerate(prices):
        close = Decimal(str(price))
        bars.append(MarketBar(
            instrument_id=instrument_id,
            asset_class=AssetClass.EQUITY,
            venue=f"{instrument_id}_EXCHANGE",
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
            source="portfolio_cli_fixture",
            adjustment="unadjusted",
        ))
    return bars


def test_portfolio_cli_accepts_csv_and_parquet_and_saves_run(
    tmp_path, monkeypatch, capsys
):
    csv_path = tmp_path / "aaa.csv"
    parquet_path = tmp_path / "bbb.parquet"
    write_bars(csv_path, make_bars("AAA", [100, 110, 121, 133.1]))
    write_bars_parquet(parquet_path, make_bars("BBB", [100, 100, 110, 121]))

    monkeypatch.setattr(sys, "argv", [
        "atlas", "research", "portfolio-backtest",
        "--input", f"AAA={csv_path}",
        "--input", f"BBB={parquet_path}",
        "--weight", "AAA=0.6",
        "--weight", "BBB=0.3",
        "--fee-bps", "0",
        "--slippage-bps", "0",
        "--periods-per-year", "252",
        "--run-dir", str(tmp_path / "runs"),
    ])

    assert main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["research_only"] is True
    assert payload["portfolio"]["instruments"] == ["AAA", "BBB"]
    assert payload["portfolio"]["weights"] == {"AAA": 0.6, "BBB": 0.3}
    assert payload["portfolio"]["cash_weight"] == pytest.approx(0.1)
    assert payload["portfolio"]["alignment"]["method"] == (
        "exact_utc_timestamp_intersection_no_forward_fill"
    )
    assert payload["portfolio"]["equity_curve_source_points"] == 4
    assert payload["portfolio"]["equity_curve_display_points"] == 4
    assert len(payload["portfolio"]["equity_curve"]) == 4
    assert {item["format"] for item in payload["inputs"]} == {"csv", "parquet"}
    assert payload["run"]["run_id"]

    artifact = tmp_path / "runs" / payload["run"]["artifact_file"]
    record = json.loads(artifact.read_text(encoding="utf-8"))
    assert record["schema_version"] == "atlas.portfolio-experiment-run.v1"
    assert record["command"] == "portfolio-backtest"
    assert len(record["datasets"]) == 2
    assert record["summary"]["periods"] == 3
    assert str(tmp_path) not in artifact.read_text(encoding="utf-8")


def test_portfolio_cli_requires_two_inputs(tmp_path, monkeypatch, capsys):
    csv_path = tmp_path / "aaa.csv"
    write_bars(csv_path, make_bars("AAA", [100, 101, 102]))
    monkeypatch.setattr(sys, "argv", [
        "atlas", "research", "portfolio-backtest", "--input", f"AAA={csv_path}",
    ])

    assert main() == 2
    assert "at least two --input arguments" in capsys.readouterr().err


def test_portfolio_cli_fails_on_incomplete_weight_map(tmp_path, monkeypatch, capsys):
    aaa = tmp_path / "aaa.csv"
    bbb = tmp_path / "bbb.csv"
    write_bars(aaa, make_bars("AAA", [100, 101, 102]))
    write_bars(bbb, make_bars("BBB", [100, 101, 102]))
    monkeypatch.setattr(sys, "argv", [
        "atlas", "research", "portfolio-backtest",
        "--input", f"AAA={aaa}", "--input", f"BBB={bbb}",
        "--weight", "AAA=0.5",
    ])

    assert main() == 2
    assert "weights must cover every instrument exactly" in capsys.readouterr().err


def test_portfolio_cli_rejects_malformed_input_assignment(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [
        "atlas", "research", "portfolio-backtest",
        "--input", "AAA",
        "--input", "BBB=bars.csv",
    ])

    assert main() == 2
    assert "--input must use INSTRUMENT=VALUE syntax" in capsys.readouterr().err


def test_portfolio_equity_curve_sample_preserves_endpoints_and_full_history_drawdown():
    equities = (100.0, 110.0, 99.0, 120.0, 108.0)
    points = tuple(
        PortfolioEquityPoint(
            timestamp=f"2025-01-0{index + 1}T00:00:00+00:00",
            equity=value,
            period_return=0.0,
            gross_exposure=1.0,
            cash_weight=0.0,
            turnover=0.0,
            transaction_cost=0.0,
            asset_returns={"AAA": 0.0, "BBB": 0.0},
        )
        for index, value in enumerate(equities)
    )

    sampled = _portfolio_equity_curve_points(points, initial_cash=100.0, max_points=3)

    assert [point["timestamp"] for point in sampled] == [
        "2025-01-01T00:00:00+00:00",
        "2025-01-03T00:00:00+00:00",
        "2025-01-05T00:00:00+00:00",
    ]
    assert [point["equity"] for point in sampled] == [100.0, 99.0, 108.0]
    assert [point["drawdown"] for point in sampled] == pytest.approx([0.0, 0.1, 0.1])
    assert "asset_returns" not in sampled[0]
