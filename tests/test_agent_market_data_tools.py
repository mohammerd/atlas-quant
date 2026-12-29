from __future__ import annotations

import pytest

from atlas_quant.agents.contracts import AgentRole, ToolCall
from atlas_quant.agents.market_data_tools import register_market_data_tools
from atlas_quant.agents.profiles import get_agent_profile
from atlas_quant.agents.registry import ToolRegistry


class FakeMarketDataReader:
    def __init__(self) -> None:
        self.snapshot_calls: list[tuple[object, ...]] = []
        self.history_calls: list[tuple[object, ...]] = []

    def snapshot(self, exchange, symbol):
        self.snapshot_calls.append((exchange, symbol))
        return {
            "fresh": True,
            "age_ms": 20,
            "event": {
                "exchange": exchange,
                "symbol": symbol,
                "event_type": "market_snapshot",
                "received_at_ms": 1_800_000_000_000,
                "data": {
                    "ticker": {"last_price": 42000.0},
                    "candle_1m": {"close": 42000.0},
                },
            },
        }

    def recent_events(self, exchange, symbol, *, limit=20):
        self.history_calls.append((exchange, symbol, limit))
        return {"exchange": exchange, "symbol": symbol, "events": []}


def build_registry(reader):
    registry = ToolRegistry()
    register_market_data_tools(registry, reader)
    return registry


def test_shared_live_market_data_tools_are_available_to_every_specialist():
    registry = build_registry(FakeMarketDataReader())
    for role in AgentRole:
        visible = {item["name"] for item in registry.available_tools(get_agent_profile(role))}
        assert {"market.data.live_snapshot", "market.data.recent_events"} <= visible


def test_live_snapshot_tool_returns_coalesced_ticker_and_candle():
    reader = FakeMarketDataReader()
    registry = build_registry(reader)
    result = registry.invoke(
        get_agent_profile(AgentRole.SCOUT),
        ToolCall(
            name="market.data.live_snapshot",
            arguments={"exchange": "binance", "symbol": "btcusdt"},
        ),
    )

    assert result.effect.value == "read_only"
    assert result.output["fresh"] is True
    assert result.output["event"]["data"]["ticker"]["last_price"] == 42000.0
    assert result.output["event"]["data"]["candle_1m"]["close"] == 42000.0
    assert reader.snapshot_calls == [("binance", "BTCUSDT")]


def test_recent_events_tool_filters_symbol_and_bounds_limit():
    reader = FakeMarketDataReader()
    registry = build_registry(reader)
    result = registry.invoke(
        get_agent_profile(AgentRole.QUANT),
        ToolCall(
            name="market.data.recent_events",
            arguments={"exchange": "bitget", "symbol": "ethusdt", "limit": 10},
        ),
    )

    assert result.output == {"exchange": "bitget", "symbol": "ETHUSDT", "events": []}
    assert reader.history_calls == [("bitget", "ETHUSDT", 10)]


@pytest.mark.parametrize(
    "arguments",
    [
        {"exchange": "unknown", "symbol": "BTCUSDT"},
        {"exchange": "binance", "symbol": "BTC/USDT"},
        {"exchange": "binance", "symbol": "BTCUSDT", "event_type": "ticker"},
        {"exchange": "binance", "symbol": "BTCUSDT", "path": "/etc/passwd"},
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
