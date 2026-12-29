"""Read-only agent tools for the shared live market-data plane."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Protocol

from atlas_quant.agents.contracts import Capability, ToolEffect
from atlas_quant.agents.registry import ToolDefinition, ToolRegistry
from atlas_quant.market_data.events import EventType, Exchange

_SYMBOL = re.compile(r"^[A-Z0-9]{5,20}$")
_INTERVALS = frozenset({"1m", "3m", "5m", "15m", "30m", "1h", "4h", "6h", "12h", "1d"})
_EVENT_TYPES = frozenset({"ticker", "candle", "trade", "book"})


class MarketDataReader(Protocol):
    """Small read-only surface required by the registered agent tools."""

    def snapshot(
        self,
        exchange: Exchange,
        symbol: str,
        event_type: EventType,
        interval: str | None = None,
    ) -> dict[str, object]: ...

    def recent_events(
        self,
        exchange: Exchange,
        symbol: str,
        *,
        event_type: EventType | None = None,
        interval: str | None = None,
        limit: int = 20,
    ) -> dict[str, object]: ...


def _validate(arguments: Mapping[str, object], *, required: set[str], optional: set[str]) -> None:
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


def _event_type(arguments: Mapping[str, object], *, required: bool) -> EventType | None:
    raw = arguments.get("event_type")
    if raw is None and not required:
        return None
    if raw not in _EVENT_TYPES:
        raise ValueError("event_type must be ticker, candle, trade or book")
    return raw  # type: ignore[return-value]


def _interval(arguments: Mapping[str, object]) -> str | None:
    raw = arguments.get("interval")
    if raw is None:
        return None
    if not isinstance(raw, str) or raw not in _INTERVALS:
        raise ValueError("interval must be one of the supported candle intervals")
    return raw


def register_market_data_tools(registry: ToolRegistry, reader: MarketDataReader) -> None:
    """Expose fresh market snapshots/history without private exchange or execution access."""
    if not isinstance(registry, ToolRegistry):
        raise TypeError("registry must be a ToolRegistry")
    if not callable(getattr(reader, "snapshot", None)) or not callable(
        getattr(reader, "recent_events", None)
    ):
        raise TypeError("reader must implement snapshot and recent_events")

    def live_snapshot(arguments: Mapping[str, object]) -> dict[str, object]:
        _validate(
            arguments,
            required={"exchange", "symbol", "event_type"},
            optional={"interval"},
        )
        return reader.snapshot(
            _exchange(arguments),
            _symbol(arguments),
            _event_type(arguments, required=True),  # type: ignore[arg-type]
            _interval(arguments),
        )

    def recent_events(arguments: Mapping[str, object]) -> dict[str, object]:
        _validate(
            arguments,
            required={"exchange", "symbol"},
            optional={"event_type", "interval", "limit"},
        )
        limit = arguments.get("limit", 20)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        return reader.recent_events(
            _exchange(arguments),
            _symbol(arguments),
            event_type=_event_type(arguments, required=False),
            interval=_interval(arguments),
            limit=limit,
        )

    registry.register(
        ToolDefinition(
            name="market.data.live_snapshot",
            description=(
                "Read the latest fresh, timestamped public spot ticker or candle snapshot "
                "from Atlas's shared market feed. Arguments: exchange (binance or bitget), "
                "symbol (for example BTCUSDT), event_type (ticker or candle), and optional interval."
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
                "Read recent normalized public spot events from the shared Atlas feed. "
                "Arguments: exchange, symbol, optional event_type, optional candle interval, "
                "and limit (1-100). Events include exchange and receive timestamps."
            ),
            capability=Capability.MARKET_DATA_READ,
            effect=ToolEffect.READ_ONLY,
            handler=recent_events,
        )
    )
