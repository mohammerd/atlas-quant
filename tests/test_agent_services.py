from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.agents.contracts import AgentRole
from atlas_quant.agents.profiles import get_agent_profile
from atlas_quant.agents.registry import ToolRegistry
from atlas_quant.agents.services import AgentToolServices
from atlas_quant.compliance.policy import ReviewStatus, ShariahReview
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.paper.ledger import PaperLedger


NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def make_bars(asset_class: AssetClass = AssetClass.CRYPTO) -> list[MarketBar]:
    currency = "USDT" if asset_class is AssetClass.CRYPTO else "USD"
    venue = "TEST_SPOT" if asset_class is AssetClass.CRYPTO else "TEST_EXCHANGE"
    unit = "BTC" if asset_class is AssetClass.CRYPTO else "shares"
    bars = []
    for index in range(65):
        close = Decimal("100") + Decimal(index)
        bars.append(
            MarketBar(
                instrument_id="BTCUSDT" if asset_class is AssetClass.CRYPTO else "TEST",
                asset_class=asset_class,
                venue=venue,
                timestamp=NOW + timedelta(days=index),
                timeframe="1d",
                open=close,
                high=close + Decimal("1"),
                low=close - Decimal("1"),
                close=close,
                volume=Decimal("1000"),
                volume_unit=unit,
                currency=currency,
                volume_type=VolumeType.TRADED,
                source="test_fixture_only",
                adjustment="unadjusted",
            )
        )
    return bars


def make_review(instrument_id: str = "BTCUSDT") -> ShariahReview:
    return ShariahReview(
        instrument_id=instrument_id,
        status=ReviewStatus.APPROVED,
        reviewer="TEST FIXTURE ONLY",
        methodology="TEST FIXTURE ONLY",
        decision_reference="TEST-ONLY-NOT-ADVISER-APPROVAL",
        reviewed_at=NOW - timedelta(days=1),
        expires_at=NOW + timedelta(days=200),
        transaction_scope="spot",
    )


def make_services(tmp_path, *, asset_class: AssetClass = AssetClass.CRYPTO, with_review=True):
    dataset = tmp_path / "btc.csv"
    write_bars(dataset, make_bars(asset_class))
    return AgentToolServices(
        datasets={"btc": dataset},
        ledger=PaperLedger(tmp_path / "paper.sqlite3"),
        run_dir=tmp_path / "runs",
        shariah_reviews={"BTCUSDT": make_review()} if with_review and asset_class is AssetClass.CRYPTO else {},
    )


def test_agent_tool_catalog_is_scoped_by_role(tmp_path):
    services = make_services(tmp_path)
    registry = ToolRegistry()
    services.register_tools(registry)

    scout_names = {item["name"] for item in registry.available_tools(get_agent_profile(AgentRole.SCOUT))}
    trader_names = {item["name"] for item in registry.available_tools(get_agent_profile(AgentRole.TRADER))}
    portfolio_names = {
        item["name"] for item in registry.available_tools(get_agent_profile(AgentRole.PORTFOLIO))
    }
    audit_names = {item["name"] for item in registry.available_tools(get_agent_profile(AgentRole.AUDIT))}

    assert {"dataset.inspect", "market.data.summary"} <= scout_names
    assert "paper.simulation.run" in trader_names
    assert "paper.simulation.run" not in scout_names
    assert "portfolio.paper.read" in portfolio_names
    assert "audit.paper.verify" not in portfolio_names
    assert "audit.paper.verify" in audit_names


def test_dataset_inspection_exposes_checksum_and_provenance_not_absolute_path(tmp_path):
    services = make_services(tmp_path)
    result = services.inspect_dataset({"dataset_id": "btc"})

    assert result["dataset_id"] == "btc"
    assert result["observation_count"] == 65
    assert len(result["sha256"]) == 64
    assert "path" not in result
    assert str(tmp_path) not in str(result)


def test_dataset_catalog_rejects_unknown_ids_and_unapproved_path_arguments(tmp_path):
    services = make_services(tmp_path)

    with pytest.raises(LookupError, match="not registered"):
        services.inspect_dataset({"dataset_id": "other"})
    with pytest.raises(ValueError, match="unsupported tool arguments"):
        services.inspect_dataset({"dataset_id": "btc", "path": "/etc/passwd"})


def test_backtest_tool_runs_existing_engine_and_persists_reproducible_run(tmp_path):
    services = make_services(tmp_path)
    result = services.run_backtest(
        {"dataset_id": "btc", "strategy": "moving_average", "fast_window": 5, "slow_window": 20}
    )

    assert result["instrument_id"] == "BTCUSDT"
    assert result["execution"] == "historical_backtest_only"
    assert result["run_id"]
    assert result["metrics"]["periods"] == 64
    assert (tmp_path / "runs" / f"{result['run_id']}.json").is_file()


def test_backtest_rejects_unknown_strategies_and_bad_windows(tmp_path):
    services = make_services(tmp_path)

    with pytest.raises(ValueError, match="strategy must"):
        services.run_backtest({"dataset_id": "btc", "strategy": "shorting"})
    with pytest.raises(ValueError, match="slow_window"):
        services.run_backtest({"dataset_id": "btc", "fast_window": 50, "slow_window": 20})


def test_trader_runs_historical_crypto_paper_simulation_through_ledger_gates(tmp_path):
    services = make_services(tmp_path)
    result = services.run_paper_simulation({"dataset_id": "btc", "strategy": "buy_and_hold"})

    assert result["execution"] == "historical_paper_simulation_only"
    assert result["live_orders_created"] == 0
    assert result["fills"] > 0
    assert result["audit_chain_verified"] is True

    portfolio = services.read_portfolio({"simulation_id": result["simulation_id"]})
    audit = services.verify_simulation_audit({"simulation_id": result["simulation_id"]})

    assert portfolio["equity"]
    assert portfolio["positions"]
    assert audit["audit_chain_verified"] is True
    assert audit["fill_count"] == result["fills"]


def test_agent_paper_trader_fails_closed_without_trusted_review(tmp_path):
    services = make_services(tmp_path, with_review=False)
    result = services.run_paper_simulation({"dataset_id": "btc", "strategy": "buy_and_hold"})

    assert result["fills"] == 0
    assert result["rejected_orders"] > 0
    assert result["audit_chain_verified"] is True


def test_initial_agent_trader_rejects_equity_until_its_readiness_path_is_integrated(tmp_path):
    services = make_services(tmp_path, asset_class=AssetClass.EQUITY)

    with pytest.raises(PermissionError, match="crypto spot only"):
        services.run_paper_simulation({"dataset_id": "btc"})


def test_portfolio_and_audit_tools_cannot_read_unknown_simulation_ids(tmp_path):
    services = make_services(tmp_path)

    with pytest.raises(LookupError, match="not available"):
        services.read_portfolio({"simulation_id": "arbitrary"})
    with pytest.raises(LookupError, match="not available"):
        services.verify_simulation_audit({"simulation_id": "arbitrary"})


def test_market_summary_returns_the_latest_validated_bar(tmp_path):
    services = make_services(tmp_path)
    result = services.market_summary({"dataset_id": "btc"})

    assert result["instrument_id"] == "BTCUSDT"
    assert result["timestamp"] == (NOW + timedelta(days=64)).isoformat()
    assert result["close"] == "164"
    assert result["execution"] == "none"



def test_saved_research_runs_are_read_by_opaque_id_not_arbitrary_path(tmp_path):
    services = make_services(tmp_path)
    first = services.run_backtest(
        {"dataset_id": "btc", "strategy": "moving_average", "fast_window": 5, "slow_window": 20}
    )
    listed = services.list_research_runs({"limit": 5})

    assert listed["runs"]
    assert listed["runs"][0]["run_id"] == first["run_id"]
    assert "file_path" not in listed["runs"][0]
    detail = services.read_research_run({"run_id": first["run_id"]})
    assert detail["run_id"] == first["run_id"]
    assert detail["dataset"]["sha256"] == first["data_sha256"]

    with pytest.raises(ValueError, match="valid Atlas experiment"):
        services.read_research_run({"run_id": "../secrets"})
    with pytest.raises(ValueError, match="unsupported tool arguments"):
        services.read_research_run({"run_id": first["run_id"], "path": "/etc/passwd"})


def test_paper_simulation_metadata_survives_a_fresh_agent_service(tmp_path):
    trader_services = make_services(tmp_path)
    simulation = trader_services.run_paper_simulation(
        {"dataset_id": "btc", "strategy": "buy_and_hold"}
    )

    # The durable worker constructs a new runtime and AgentToolServices per job.
    portfolio_services = make_services(tmp_path)
    portfolio = portfolio_services.read_portfolio(
        {"simulation_id": simulation["simulation_id"]}
    )
    audit = portfolio_services.verify_simulation_audit(
        {"simulation_id": simulation["simulation_id"]}
    )

    assert portfolio["simulation_id"] == simulation["simulation_id"]
    assert portfolio["simulation_only"] is True
    assert portfolio["equity"] == simulation["ending_equity"]
    assert portfolio["positions"]
    assert audit["audit_chain_verified"] is True
    assert audit["order_count"] == simulation["orders"]
    assert audit["fill_count"] == simulation["fills"]
    assert audit["decision_count"] == simulation["decision_count"]
    assert audit["decisions"]
    assert audit["decisions_truncated"] is False
    metadata_path = (
        tmp_path
        / "runs"
        / "paper-simulations"
        / f"{simulation['simulation_id']}.json"
    )
    metadata = metadata_path.read_text(encoding="utf-8")
    assert '"decision_count":' in metadata
    assert '"decisions":' not in metadata
