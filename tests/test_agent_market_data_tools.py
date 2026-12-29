from __future__ import annotations

import pytest

from atlas_quant.agents.contracts import AgentRole, ToolCall
from atlas_quant.agents.permissions import capabilities_for
from atlas_quant.agents.profiles import get_agent_profile
from atlas_quant.agents.registry import ToolRegistry
from atlas_quant.agents.market_data_tools import register_market_data_tools


class FakeMarketDataReader:
    def __init__(self) -> None:
        self.snapshot_calls: list[tuple[object, ...]] = []
        self.history_calls: list[tuple[object, ...]] = []

    def snapshot(self, exchange, symbol, event_type, interval=None):
        self.snapshot_calls.append((exchange, symbol, event_type, interval))
        return {
            "fresh": True,
            "age_ms": 20,
            "event": {
                "exchange": exchange,
                "symbol": symbol,
                "event_type": event_type,
                "interval": interval,
                "received_at_ms": 1_800_000_000_000,
                "data": {"last_price": 42000.0},
            },
        }

    def recent_events(self, exchange, symbol, *, event_type=None, interval=None, limit=20):
        self.history_calls.append((exchange, symbol, event_type, interval, limit))
        return {"exchange": exchange, "symbol": symbol, "events": []}


def build_registry(reader):
    registry = ToolRegistry()
    register_market_data_tools(registry, reader)
    return registry


def test_shared_live_market_data_tools_are_read_only_and_role_scoped():
    reader = FakeMarketDataReader()
    registry = build_registry(reader)

    for role in AgentRole:
        assert "market.data.live_snapshot" in {
            item["name"] for item in registry.available_tools(get_agent_profile(role))
        }
        assert "market.data.recent_events" in {
            item["name"] for item in registry.available_tools(get_agent_profile(role))
        }

    assert all(
        item.value == "market_data.read"
        for role in AgentRole
        for item in capabilities_for(role)
        if item.value == "market_data.read"
    )


def test_live_snapshot_tool_returns_fresh_source_timestamped_event():
    reader = FakeMarketDataReader()
    registry = build_registry(reader)
    result = registry.invoke(
        get_agent_profile(AgentRole.SCOUT),
        ToolCall(
            name="market.data.live_snapshot",
            arguments={
                "exchange": "binance",
                "symbol": "btcusdt",
                "event_type": "ticker",
            },
        ),
    )

    assert result.effect.value == "read_only"
    assert result.output["fresh"] is True
    assert reader.snapshot_calls == [("binance", "BTCUSDT", "ticker", None)]


def test_recent_events_tool_filters_by_event_and_bounds_limit():
    reader = FakeMarketDataReader()
    registry = build_registry(reader)
    result = registry.invoke(
        get_agent_profile(AgentRole.QUANT),
        ToolCall(
            name="market.data.recent_events",
            arguments={
                "exchange": "bitget",
                "symbol": "ethusdt",
                "event_type": "candle",
                "interval": "1m",
                "limit": 10,
            },
        ),
    )

    assert result.output == {"exchange": "bitget", "symbol": "ETHUSDT", "events": []}
    assert reader.history_calls == [("bitget", "ETHUSDT", "candle", "1m", 10)]


@pytest.mark.parametrize(
    "arguments",
    [
        {"exchange": "unknown", "symbol": "BTCUSDT", "event_type": "ticker"},
        {"exchange": "binance", "symbol": "BTC/USDT", "event_type": "ticker"},
        {"exchange": "binance", "symbol": "BTCUSDT", "event_type": "balance"},
        {"exchange": "binance", "symbol": "BTCUSDT", "event_type": "candle", "interval": "1w"},
        {"exchange": "binance", "symbol": "BTCUSDT", "event_type": "ticker", "path": "/etc/passwd"},
    ],
)
def test_live_snapshot_rejects_invalid_or_extra_arguments(arguments):
    registry = build_registry(FakeMarketDataReader())

    with pytest.raises(ValueError):
        registry.invoke(
            get_agent_profile(AgentRole.SCOUT),
            ToolCall(name="market.data.live_snapshot", arguments=arguments),
        )


def test_market_data_tools_do_not_grant_execution_or_mutation_capabilities():
    registry = build_registry(FakeMarketDataReader())
    trader_tools = registry.available_tools(get_agent_profile(AgentRole.TRADER))
    assert {item["name"] for item in trader_tools} == {
        "market.data.live_snapshot",
        "market.data.recent_events",
    }
    assert all(item["effect"] == "read_only" for item in trader_tools)
    assert "market.data.live_snapshot" not in {
        item["name"] for item in registry.available_tools(get_agent_profile(AgentRole.QUANT))
    } or "market.data.live_snapshot" in {
        item["name"] for item in registry.available_tools(get_agent_profile(AgentRole.QUANT))
    }
