from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.agents.contracts import AgentPlan, ToolCall
from atlas_quant.agents.profiles import AgentProfile
from atlas_quant.agents.providers.openai_compatible import OpenAICompatibleProvider
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant import cli


def _write_crypto_fixture(path):
    now = datetime(2026, 12, 1, tzinfo=UTC)
    bars = []
    for index in range(4):
        price = Decimal("100") + index
        bars.append(
            MarketBar(
                instrument_id="BTCUSDT",
                asset_class=AssetClass.CRYPTO,
                venue="TEST_SPOT",
                timestamp=now + timedelta(days=index),
                timeframe="1d",
                open=price,
                high=price + Decimal("1"),
                low=price - Decimal("1"),
                close=price,
                volume=Decimal("100"),
                volume_unit="BTC",
                currency="USDT",
                volume_type=VolumeType.TRADED,
                source="test_fixture_only",
                adjustment="unadjusted",
            )
        )
    write_bars(path, bars)


def test_agent_cli_runs_local_scout_with_host_registered_dataset(
    tmp_path, monkeypatch, capsys
):
    data_dir = tmp_path / "datasets"
    data_dir.mkdir()
    _write_crypto_fixture(data_dir / "btc.csv")
    monkeypatch.setenv("ATLAS_AGENT_BASE_URL", "https://llm.example.test/v1")
    monkeypatch.setenv("ATLAS_AGENT_MODEL", "test-model")

    def fake_plan(
        self,
        *,
        profile: AgentProfile,
        request,
        available_tools,
    ) -> AgentPlan:
        assert profile.role.value == "scout"
        assert any(item["name"] == "dataset.inspect" for item in available_tools)
        return AgentPlan(
            summary="Inspect the registered BTC dataset.",
            tool_calls=(ToolCall("dataset.inspect", {"dataset_id": "btc"}),),
        )

    monkeypatch.setattr(OpenAICompatibleProvider, "plan", fake_plan)
    monkeypatch.setattr(sys, "argv", [
        "atlas",
        "agent",
        "run",
        "--role",
        "scout",
        "--task",
        "Inspect the BTC dataset.",
        "--datasets-dir",
        str(data_dir),
        "--ledger",
        str(tmp_path / "ledger.sqlite3"),
        "--run-dir",
        str(tmp_path / "runs"),
    ])

    assert cli.main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output["agent"] == "scout"
    assert output["tool_results"][0]["tool_name"] == "dataset.inspect"
    assert output["tool_results"][0]["output"]["instrument_id"] == "BTCUSDT"


def test_agent_cli_requires_provider_configuration(monkeypatch, tmp_path, capsys):
    data_dir = tmp_path / "datasets"
    data_dir.mkdir()
    _write_crypto_fixture(data_dir / "btc.csv")
    monkeypatch.delenv("ATLAS_AGENT_BASE_URL", raising=False)
    monkeypatch.delenv("ATLAS_AGENT_MODEL", raising=False)
    monkeypatch.setattr(sys, "argv", [
        "atlas",
        "agent",
        "run",
        "--role",
        "scout",
        "--task",
        "Inspect data.",
        "--datasets-dir",
        str(data_dir),
        "--ledger",
        str(tmp_path / "ledger.sqlite3"),
    ])

    assert cli.main() == 2
    assert "ATLAS_AGENT_BASE_URL" in capsys.readouterr().err
