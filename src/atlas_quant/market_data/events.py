"""Versioned normalized public spot-market snapshots."""

from __future__ import annotations

import math
import re
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

Exchange = Literal["binance", "bitget"]
EventType = Literal["market_snapshot"]
_SYMBOL = re.compile(r"^[A-Z0-9]{5,20}$")


def _validate_json_value(value: Any, *, depth: int = 0) -> None:
    if depth > 5:
        raise ValueError("market event data nesting exceeds the supported depth")
    if value is None or isinstance(value, (str, bool, int)):
        if isinstance(value, str) and len(value) > 2048:
            raise ValueError("market event strings are limited to 2048 characters")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("market event data cannot contain non-finite numbers")
        return
    if isinstance(value, dict):
        if len(value) > 64:
            raise ValueError("market event objects are limited to 64 fields")
        for key, item in value.items():
            if not isinstance(key, str) or not key or len(key) > 80:
                raise ValueError("market event keys must contain 1-80 characters")
            _validate_json_value(item, depth=depth + 1)
        return
    if isinstance(value, list):
        if len(value) > 128:
            raise ValueError("market event arrays are limited to 128 items")
        for item in value:
            _validate_json_value(item, depth=depth + 1)
        return
    raise ValueError("market event data must contain JSON-compatible values")


class MarketEvent(BaseModel):
    """One symbol's coalesced ticker and 1-minute candle snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    event_id: str = Field(default_factory=lambda: uuid4().hex, min_length=32, max_length=32)
    exchange: Exchange
    symbol: str
    event_type: EventType = "market_snapshot"
    exchange_time_ms: int = Field(gt=0)
    received_at_ms: int = Field(gt=0)
    data: dict[str, Any]

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not _SYMBOL.fullmatch(normalized):
            raise ValueError("symbol must be a normalized uppercase spot pair")
        return normalized

    @field_validator("data")
    @classmethod
    def validate_data(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not value or len(value) > 64:
            raise ValueError("event data must contain between 1 and 64 fields")
        _validate_json_value(value)
        if not isinstance(value.get("ticker"), dict):
            raise ValueError("market snapshots must include a ticker object")
        candle = value.get("candle_1m")
        if candle is not None and not isinstance(candle, dict):
            raise ValueError("candle_1m must be an object when present")
        return value
