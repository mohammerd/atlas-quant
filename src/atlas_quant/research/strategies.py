"""Transparent baseline strategies. Strategy methods receive history only."""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Sequence
from typing import Protocol

from atlas_quant.models import MarketBar


class LongOnlyStrategy(Protocol):
    """A strategy returns a target cash/long allocation in [0, 1]."""

    name: str

    def target_weight(self, history: Sequence[MarketBar]) -> float:
        """Return a target weight using bars available through the latest bar only."""


@dataclass(frozen=True, slots=True)
class BuyAndHold:
    """Long-only buy-and-hold research benchmark."""

    name: str = "buy_and_hold"

    def target_weight(self, history: Sequence[MarketBar]) -> float:
        return 1.0 if history else 0.0


@dataclass(frozen=True, slots=True)
class MovingAverageTrend:
    """Long/cash moving-average trend baseline, with no short positions."""

    fast_window: int = 20
    slow_window: int = 50
    name: str = "moving_average_trend"

    def __post_init__(self) -> None:
        if self.fast_window < 2:
            raise ValueError("fast_window must be at least 2")
        if self.slow_window <= self.fast_window:
            raise ValueError("slow_window must be greater than fast_window")

    def target_weight(self, history: Sequence[MarketBar]) -> float:
        if len(history) < self.slow_window:
            return 0.0
        fast_closes = [float(bar.close) for bar in history[-self.fast_window :]]
        slow_closes = [float(bar.close) for bar in history[-self.slow_window :]]
        fast_average = sum(fast_closes) / self.fast_window
        slow_average = sum(slow_closes) / self.slow_window
        latest_close = float(history[-1].close)
        return 1.0 if latest_close > slow_average and fast_average > slow_average else 0.0
