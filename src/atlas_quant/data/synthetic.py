"""Deterministic synthetic OHLCV generator for demo-only research fixtures."""
from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.models import AssetClass, MarketBar, VolumeType


def generate_bars(rows: int, seed: int) -> list[MarketBar]:
    """Generate reproducible, explicitly synthetic daily equity-like bars."""
    if rows < 60:
        raise ValueError("at least 60 rows are recommended for a moving-average demonstration")
    rng = random.Random(seed)
    timestamp = datetime(2025, 1, 1, tzinfo=UTC)
    close = 100.0
    bars: list[MarketBar] = []
    index = 0
    while len(bars) < rows:
        if timestamp.weekday() < 5:
            drift = 0.0007 if index < rows // 3 or index >= 2 * rows // 3 else -0.0004
            daily_return = drift + rng.gauss(0.0, 0.012)
            open_price = close * (1.0 + rng.gauss(0.0, 0.002))
            close = max(1.0, close * (1.0 + daily_return))
            high = max(open_price, close) * (1.0 + abs(rng.gauss(0.002, 0.001)))
            low = min(open_price, close) * (1.0 - abs(rng.gauss(0.002, 0.001)))
            bars.append(MarketBar(
                instrument_id="SIM-EQUITY",
                asset_class=AssetClass.EQUITY,
                venue="SYNTHETIC_SIMULATOR",
                timestamp=timestamp,
                timeframe="1d",
                open=Decimal(f"{open_price:.6f}"),
                high=Decimal(f"{high:.6f}"),
                low=Decimal(f"{low:.6f}"),
                close=Decimal(f"{close:.6f}"),
                volume=Decimal(str(rng.randint(100_000, 2_000_000))),
                volume_unit="synthetic_units",
                currency="USD",
                volume_type=VolumeType.TRADED,
                source="synthetic_simulation_not_market_data",
                adjustment="unadjusted_synthetic",
            ))
            index += 1
        timestamp += timedelta(days=1)
    return bars
