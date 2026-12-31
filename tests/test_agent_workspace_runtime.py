from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from atlas_quant.agents.contracts import AgentPlan, AgentRequest, AgentRole, ToolCall
from atlas_quant.agents import workspace_runtime
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType


NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def make_bars() -> list[MarketBar]:
    bars = []
    for index in range(65):
        close = Decimal("100") + Decimal(index)
        bars.append(
            MarketBar(
                instrument_id="BTCUSDT",
                asset_class=AssetClass.CRYPTO,
                venue="TEST_SPOT",
                timestamp=NOW + timedelta(days=index),
                timeframe="1d",
                open=close,
                high=close + Decimal("1"),
                low=close - Decimal("1"),
                close=close,
                volume=Decimal("1000"),
                volume_unit="BTC",
                currency="USDT",
                volume_type=VolumeType.TRADED,
                source="test_fixture_only",
                adjustment="unadjusted",
            )
        )
    return bars


def make_workspace(tmp_path: Path, *, dataset_path: str = "datasets/btc.csv") -> tuple[Path, UUID]:
    workspace_id = uuid4()
    workspace_dir = tmp_path / str(workspace_id)
    data_dir = workspace_dir / "datasets"
    data_dir.mkdir(parents=True)
    write_bars(data_dir / "btc.csv", make_bars())
    manifest = {
        "datasets": {"btc": dataset_path},
        "paper_ledger": "state/paper-ledger.sqlite3",
        "run_dir": "state/runs",
    }
    (workspace_dir / "workspace.json").write_text(json.dumps(manifest), encoding="utf-8")
    return workspace_dir, workspace_id


class InspectProvider:
    def __init__(self, config) -> None:
        self.config = config

    def plan(self, *, profile, request, available_tools):
        assert profile.role is AgentRole.SCOUT
        assert any(item["name"] == "dataset.inspect" for item in available_tools)
        return AgentPlan(
            summary="Inspect the registered dataset.",
            tool_calls=(ToolCall("dataset.inspect", {"dataset_id": "btc"}),),
        )


class PaperProvider:
    def __init__(self, config) -> None:
        self.config = config

    def plan(self, *, profile, request, available_tools):
        assert profile.role is AgentRole.TRADER
        assert any(item["name"] == "paper.simulation.run" for item in available_tools)
        return AgentPlan(
            summary="Run a bounded historical paper simulation.",
            tool_calls=(
                ToolCall("paper.simulation.run", {"dataset_id": "btc", "strategy": "buy_and_hold"}),
            ),
        )


def configure_provider(monkeypatch, provider_class=InspectProvider):
    monkeypatch.setenv("ATLAS_AGENT_BASE_URL", "https://llm.example.test/v1")
    monkeypatch.setenv("ATLAS_AGENT_MODEL", "atlas-test-model")
    monkeypatch.setenv("ATLAS_AGENT_API_KEY", "test-secret-do-not-log")
    monkeypatch.setattr(workspace_runtime, "OpenAICompatibleProvider", provider_class)


def test_builtin_factory_builds_isolated_runtime_from_operator_manifest(tmp_path, monkeypatch):
    workspace_dir, workspace_id = make_workspace(tmp_path)
    monkeypatch.setenv("ATLAS_AGENT_WORKSPACE_ROOT", str(tmp_path))
    configure_provider(monkeypatch)

    factory = workspace_runtime.build_runtime_factory()
    runtime = factory(workspace_id)
    execution = runtime.execute(
        "scout",
        AgentRequest(
            request_id="workspace-task-1",
            task="Inspect the registered BTC dataset.",
            context={"dataset_path": "/etc/passwd", "provider_url": "https://attacker.invalid"},
        ),
    )

    assert execution.summary == "Inspect the registered dataset."
    assert execution.tool_results[0].tool_name == "dataset.inspect"
    output = execution.tool_results[0].output
    assert output["dataset_id"] == "btc"
    assert output["observation_count"] == 65
    assert "path" not in output
    assert (workspace_dir / "state" / "paper-ledger.sqlite3").is_file()
    assert (workspace_dir / "state" / "runs").is_dir()


def test_builtin_factory_uses_host_configured_provider_not_job_context(tmp_path, monkeypatch):
    _, workspace_id = make_workspace(tmp_path)
    monkeypatch.setenv("ATLAS_AGENT_WORKSPACE_ROOT", str(tmp_path))
    configure_provider(monkeypatch)

    runtime = workspace_runtime.build_runtime_factory()(workspace_id)
    provider = runtime._provider

    assert isinstance(provider, InspectProvider)
    assert provider.config.base_url == "https://llm.example.test/v1"
    assert provider.config.model == "atlas-test-model"
    assert "test-secret-do-not-log" not in repr(provider.config)


def test_workspace_manifest_rejects_dataset_path_traversal(tmp_path, monkeypatch):
    outside = tmp_path / "outside.csv"
    write_bars(outside, make_bars())
    workspace_id = uuid4()
    workspace_dir = tmp_path / str(workspace_id)
    workspace_dir.mkdir()
    (workspace_dir / "workspace.json").write_text(
        json.dumps({"datasets": {"outside": "../outside.csv"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ATLAS_AGENT_WORKSPACE_ROOT", str(tmp_path))
    configure_provider(monkeypatch)

    factory = workspace_runtime.build_runtime_factory()
    with pytest.raises(ValueError, match="relative path within its workspace"):
        factory(workspace_id)


def test_workspace_directory_rejects_symlink_alias_to_another_workspace(tmp_path, monkeypatch):
    _, target_workspace_id = make_workspace(tmp_path)
    aliased_workspace_id = uuid4()
    (tmp_path / str(aliased_workspace_id)).symlink_to(
        tmp_path / str(target_workspace_id),
        target_is_directory=True,
    )
    monkeypatch.setenv("ATLAS_AGENT_WORKSPACE_ROOT", str(tmp_path))
    configure_provider(monkeypatch)

    factory = workspace_runtime.build_runtime_factory()
    with pytest.raises(FileNotFoundError, match="must not be a symlink"):
        factory(aliased_workspace_id)


def test_workspace_manifest_rejects_dataset_ids_that_normalize_to_duplicates(tmp_path, monkeypatch):
    workspace_dir, workspace_id = make_workspace(tmp_path)
    write_bars(workspace_dir / "datasets" / "other.csv", make_bars())
    (workspace_dir / "workspace.json").write_text(
        json.dumps(
            {
                "datasets": {
                    "btc": "datasets/btc.csv",
                    " btc ": "datasets/other.csv",
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ATLAS_AGENT_WORKSPACE_ROOT", str(tmp_path))
    configure_provider(monkeypatch)

    factory = workspace_runtime.build_runtime_factory()
    with pytest.raises(ValueError, match="unique after normalization"):
        factory(workspace_id)


def test_workspace_manifest_rejects_unknown_fields(tmp_path, monkeypatch):
    _, workspace_id = make_workspace(tmp_path)
    workspace_dir = tmp_path / str(workspace_id)
    manifest = json.loads((workspace_dir / "workspace.json").read_text(encoding="utf-8"))
    manifest["provider_url"] = "https://untrusted.example"
    (workspace_dir / "workspace.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("ATLAS_AGENT_WORKSPACE_ROOT", str(tmp_path))
    configure_provider(monkeypatch)

    factory = workspace_runtime.build_runtime_factory()
    with pytest.raises(ValueError, match="missing or unsupported fields"):
        factory(workspace_id)


def test_agent_trader_cannot_paper_fill_without_operator_review_evidence(tmp_path, monkeypatch):
    workspace_dir, workspace_id = make_workspace(tmp_path)
    monkeypatch.setenv("ATLAS_AGENT_WORKSPACE_ROOT", str(tmp_path))
    configure_provider(monkeypatch, PaperProvider)

    runtime = workspace_runtime.build_runtime_factory()(workspace_id)
    execution = runtime.execute(
        "trader",
        AgentRequest(request_id="workspace-task-2", task="Paper simulate BTC."),
    )

    result = execution.tool_results[0].output
    assert result["execution"] == "historical_paper_simulation_only"
    assert result["live_orders_created"] == 0
    assert result["fills"] == 0
    assert result["rejected_orders"] > 0
    assert result["audit_chain_verified"] is True
    assert (workspace_dir / "state" / "paper-ledger.sqlite3").is_file()


def test_workspace_factory_requires_existing_persistent_root(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_AGENT_WORKSPACE_ROOT", str(tmp_path / "missing"))
    monkeypatch.setenv("ATLAS_AGENT_BASE_URL", "https://llm.example.test/v1")
    monkeypatch.setenv("ATLAS_AGENT_MODEL", "atlas-test-model")

    with pytest.raises(ValueError, match="existing directory"):
        workspace_runtime.build_runtime_factory()

def test_new_workspace_bootstraps_public_btc_and_eth_datasets(tmp_path, monkeypatch):
    workspace_id = uuid4()
    calls: list[str] = []

    def fetch_public_bars(symbol: str, **kwargs):
        calls.append(symbol)
        assert kwargs["interval"] == "1d"
        assert kwargs["limit"] == 365
        return make_bars()

    monkeypatch.setenv("ATLAS_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setattr(workspace_runtime, "fetch_binance_spot_bars", fetch_public_bars)
    configure_provider(monkeypatch)

    runtime = workspace_runtime.build_runtime_factory()(workspace_id)
    execution = runtime.execute(
        "scout",
        AgentRequest(request_id="workspace-starter-task", task="Inspect the BTC dataset."),
    )

    workspace_dir = tmp_path / str(workspace_id)
    manifest = json.loads((workspace_dir / "workspace.json").read_text(encoding="utf-8"))
    assert calls == ["BTCUSDT", "ETHUSDT"]
    assert manifest["datasets"] == {
        "btc": "default-market-data/BTCUSDT-1d.csv",
        "eth": "default-market-data/ETHUSDT-1d.csv",
    }
    assert (workspace_dir / manifest["datasets"]["btc"]).is_file()
    assert (workspace_dir / manifest["datasets"]["eth"]).is_file()
    assert execution.tool_results[0].tool_name == "dataset.inspect"
    assert execution.tool_results[0].output["dataset_id"] == "btc"
    assert execution.tool_results[0].output["observation_count"] == 65
