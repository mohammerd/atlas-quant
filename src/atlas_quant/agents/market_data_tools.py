"""Read-only agent tools for the shared live market-data plane."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Protocol

from atlas_quant.agents.contracts import Capability, ToolEffect
from atlas_quant.agents.registry import ToolDefinition, ToolRegistry
from atlas_quant.market_data.events import Exchange

_SYMBOL = re.compile(r"^[A-Z0-9]{5,20}$")


class MarketDataReader(Protocol):
    """Small read-only surface required by the registered agent tools."""

    def snapshot(self, exchange: Exchange, symbol: str) -> dict[str, object]: ...

    def recent_events(
        self,
        exchange: Exchange,
        symbol: str,
        *,
        limit: int = 20,
    ) -> dict[str, object]: ...


def _validate(
    arguments: Mapping[str, object],
    *,
    required: set[str],
    optional: set[str],
) -> None:
    missing = required - set(arguments)
    unexpected = set(arguments) - required - optional
    if missing:
        raise ValueError(f"missing market-data arguments: {', '.join(sorted(missing))}")
    if unexpected:
        raise ValueError(f"unsupported market-data arguments: {', '.join(sorted(unexpected))}")


def _exchange(arguments: Mapping[str, object]) -> Exchange:
    raw = arguments.get("exchange")
    if raw not in {"binance", "bitget"}:
        raise ValueError("exchange must be 'binance' or 'bitget'")
    return raw  # type: ignore[return-value]


def _symbol(arguments: Mapping[str, object]) -> str:
    raw = arguments.get("symbol")
    if not isinstance(raw, str):
        raise ValueError("symbol must be a string")
    normalized = raw.strip().upper()
    if not _SYMBOL.fullmatch(normalized):
        raise ValueError("symbol must be an uppercase spot pair such as BTCUSDT")
    return normalized


def register_market_data_tools(registry: ToolRegistry, reader: MarketDataReader) -> None:
    """Expose fresh snapshots/history without private exchange or execution access."""
    if not isinstance(registry, ToolRegistry):
        raise TypeError("registry must be a ToolRegistry")
    if not callable(getattr(reader, "snapshot", None)) or not callable(
        getattr(reader, "recent_events", None)
    ):
        raise TypeError("reader must implement snapshot and recent_events")

    def live_snapshot(arguments: Mapping[str, object]) -> dict[str, object]:
        _validate(arguments, required={"exchange", "symbol"}, optional=set())
        return reader.snapshot(_exchange(arguments), _symbol(arguments))

    def recent_events(arguments: Mapping[str, object]) -> dict[str, object]:
        _validate(arguments, required={"exchange", "symbol"}, optional={"limit"})
        limit = arguments.get("limit", 20)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        return reader.recent_events(_exchange(arguments), _symbol(arguments), limit=limit)

    registry.register(
        ToolDefinition(
            name="market.data.live_snapshot",
            description=(
                "Read the latest fresh, timestamped public spot ticker and 1-minute candle "
                "snapshot from Atlas's shared feed. Arguments: exchange (binance or bitget) "
                "and symbol (for example BTCUSDT)."
            ),
            capability=Capability.MARKET_DATA_READ,
            effect=ToolEffect.READ_ONLY,
            handler=live_snapshot,
        )
    )
    registry.register(
        ToolDefinition(
            name="market.data.recent_events",
            description=(
                "Read recent coalesced public spot market snapshots from Atlas's shared feed. "
                "Arguments: exchange, symbol, and optional limit (1-100). Snapshots include "
                "exchange time, receive time, ticker data and the current 1-minute candle."
            ),
            capability=Capability.MARKET_DATA_READ,
            effect=ToolEffect.READ_ONLY,
            handler=recent_events,
        )
    )
