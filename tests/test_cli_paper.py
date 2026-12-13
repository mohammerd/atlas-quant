import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.cli import main
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.paper.contracts import PaperOrderStatus
from atlas_quant.paper.ledger import PaperLedger


def make_bars():
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=7)
    prices = [100, 99, 98, 101, 104, 107, 110, 108]
    bars = []
    for index, raw_price in enumerate(prices):
        price = Decimal(str(raw_price))
        bars.append(MarketBar(
            instrument_id="TEST-EQUITY",
            asset_class=AssetClass.EQUITY,
            venue="TEST_EXCHANGE",
            timestamp=start + timedelta(days=index),
            timeframe="1d",
            open=price,
            high=price * Decimal("1.01"),
            low=price * Decimal("0.99"),
            close=price,
            volume=Decimal("1000"),
            volume_unit="shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="paper_cli_test_fixture",
            adjustment="split_adjusted_test_fixture",
        ))
    return bars


def test_paper_dashboard_export_contains_read_only_account_state(
    tmp_path, monkeypatch, capsys
):
    database = tmp_path / "paper.sqlite"
    dataset = tmp_path / "bars.csv"
    dashboard_file = tmp_path / "paper-dashboard.json"
    write_bars(dataset, make_bars())

    monkeypatch.setattr(sys, "argv", [
        "atlas", "paper", "account-create",
        "--database", str(database),
        "--account-id", "dashboard-demo",
        "--base-currency", "USD",
        "--opening-cash", "10000",
    ])
    assert main() == 0
    capsys.readouterr()

    monkeypatch.setattr(sys, "argv", [
        "atlas", "paper", "propose",
        "--database", str(database),
        "--account-id", "dashboard-demo",
        "--input", str(dataset),
        "--strategy", "buy-and-hold",
        "--strategy-version", "1.0.0",
        "--minimum-trade-notional", "0",
    ])
    assert main() == 0
    proposal = json.loads(capsys.readouterr().out)
    assert proposal["paper_order"]["status"] == "pending_review"

    monkeypatch.setattr(sys, "argv", [
        "atlas", "paper", "dashboard-export",
        "--database", str(database),
        "--account-id", "dashboard-demo",
        "--output", str(dashboard_file),
    ])
    assert main() == 0
    export_result = json.loads(capsys.readouterr().out)
    assert export_result["audit_chain_valid"] is True
    assert export_result["order_count"] == 1

    dashboard = json.loads(dashboard_file.read_text(encoding="utf-8"))
    assert dashboard["schema_version"] == "atlas.paper-dashboard.v1"
    assert dashboard["paper_only"] is True
    assert dashboard["execution_enabled"] is False
    assert dashboard["account_id"] == "dashboard-demo"
    assert dashboard["snapshot"]["equity"] == "10000"
    assert dashboard["cash_balances"][0]["available"] == "10000"
    assert dashboard["orders"][0]["order_id"] == proposal["paper_order"]["order_id"]
    assert dashboard["orders"][0]["status"] == "pending_review"
    assert dashboard["orders"][0]["risk_outcome"] == "not_evaluated"
    assert dashboard["orders"][0]["shariah_review_status"] == "not_recorded"
    assert dashboard["orders"][0]["pretrade_allowed"] is None
    assert dashboard["fill_count"] == 0
    assert dashboard["audit_chain_valid"] is True


def test_paper_cli_records_buy_proposal_as_pending_without_creating_a_fill(
    tmp_path, monkeypatch, capsys
):
    database = tmp_path / "paper.sqlite"
    dataset = tmp_path / "bars.csv"
    write_bars(dataset, make_bars())

    monkeypatch.setattr(sys, "argv", [
        "atlas", "paper", "account-create",
        "--database", str(database),
        "--account-id", "demo",
        "--base-currency", "USD",
        "--opening-cash", "10000",
    ])
    assert main() == 0
    account_result = json.loads(capsys.readouterr().out)
    assert account_result["created"] is True
    assert account_result["paper_only"] is True

    command = [
        "atlas", "paper", "propose",
        "--database", str(database),
        "--account-id", "demo",
        "--input", str(dataset),
        "--strategy", "buy-and-hold",
        "--strategy-version", "1.0.0",
        "--minimum-trade-notional", "0",
    ]
    monkeypatch.setattr(sys, "argv", command)
    assert main() == 0
    result = json.loads(capsys.readouterr().out)

    assert result["paper_only"] is True
    assert result["execution_enabled"] is False
    assert result["proposal"]["action"] == "buy"
    assert result["intent"]["side"] == "buy"
    assert result["paper_order"]["status"] == "pending_review"
    assert result["paper_order"]["created"] is True
    assert result["pretrade"]["risk_evaluation"] == "not_run"
    assert result["pretrade"]["shariah_evaluation"] == "not_run"
    assert result["dataset"]["provenance"]["status"] == "missing"

    order_id = result["paper_order"]["order_id"]
    ledger = PaperLedger(database)
    order = ledger.get_order("demo", order_id)
    assert order is not None
    assert order.status is PaperOrderStatus.PENDING_REVIEW
    assert ledger.get_fills("demo") == ()
    assert ledger.verify_audit_chain("demo") is True

    # Re-running the same signal does not create another order or mutate its audit record.
    monkeypatch.setattr(sys, "argv", command)
    assert main() == 0
    repeated = json.loads(capsys.readouterr().out)
    assert repeated["intent"]["intent_id"] == result["intent"]["intent_id"]
    assert repeated["paper_order"]["order_id"] == order_id
    assert repeated["paper_order"]["created"] is False
    assert ledger.get_fills("demo") == ()
