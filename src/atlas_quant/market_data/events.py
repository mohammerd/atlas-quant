"""Versioned event contract shared by exchange feeds, API clients and agents."""

from __future__ import annotations

import math
import re
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

Exchange = Literal["binance", "bitget"]
EventType = Literal["ticker", "candle", "trade", "book"]
_SYMBOL = re.compile(r"^[A-Z0-9]{5,20}$")
_INTERVAL = re.compile(r"^(1m|3m|5m|15m|30m|1h|4h|6h|12h|1d)$")


class MarketEvent(BaseModel):
    """Canonical spot-market event; timestamps are Unix milliseconds in UTC."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    event_id: str = Field(default_factory=lambda: uuid4().hex, min_length=32, max_length=32)
    exchange: Exchange
    symbol: str
    event_type: EventType
    interval: str | None = None
    exchange_time_ms: int = Field(gt=0)
    received_at_ms: int = Field(gt=0)
    data: dict[str, str | int | float | bool | None]

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not _SYMBOL.fullmatch(normalized):
            raise ValueError("symbol must be a normalized uppercase spot pair")
        return normalized

    @field_validator("interval")
    @classmethod
    def validate_interval(cls, value: str | None) -> str | None:
        if value is not None and not _INTERVAL.fullmatch(value):
            raise ValueError("interval is not a supported spot candle interval")
        return value

    @field_validator("data")
    @classmethod
    def validate_data(cls, value: dict[str, str | int | float | bool | None]):
        if not value or len(value) > 64:
            raise ValueError("event data must contain between 1 and 64 fields")
        for key, item in value.items():
            if not key or len(key) > 80:
                raise ValueError("event data keys must contain 1-80 characters")
            if isinstance(item, float) and not math.isfinite(item):
                raise ValueError("event data cannot contain non-finite numbers")
            if isinstance(item, str) and len(item) > 2048:
                raise ValueError("event data strings are limited to 2048 characters")
        return value
