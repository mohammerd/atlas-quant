"""Canonical market-data domain models."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

class AssetClass(StrEnum):
    EQUITY = "equity"
    FX = "fx"
    CRYPTO = "crypto"
    COMMODITY = "commodity"
    OTHER = "other"

class VolumeType(StrEnum):
    TRADED = "traded"
    TICK = "tick"
    NOT_AVAILABLE = "not_available"

@dataclass(frozen=True, slots=True)
class MarketBar:
    instrument_id: str
    asset_class: AssetClass
    venue: str
    timestamp: datetime
    timeframe: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    volume_unit: str
    currency: str
    volume_type: VolumeType
    source: str
    adjustment: str

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        for field_name in ("instrument_id", "venue", "timeframe", "volume_unit", "currency", "source"):
            if not getattr(self, field_name).strip():
                raise ValueError(f"{field_name} must not be empty")

@dataclass(frozen=True, slots=True)
class DatasetIssue:
    code: str
    message: str
    row_number: int | None = None

@dataclass(frozen=True, slots=True)
class ValidationReport:
    total_rows: int
    valid_rows: int
    issues: tuple[DatasetIssue, ...]

    @property
    def is_valid(self) -> bool:
        return not self.issues
