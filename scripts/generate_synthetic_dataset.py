"""Generate deterministic synthetic OHLCV data for demos only.

This output is simulated data, not historical market data and must never be
used to claim strategy profitability or make investment decisions.
"""
from __future__ import annotations

import argparse
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.data.csv_provider import write_bars
from atlas_quant.models import AssetClass, MarketBar, VolumeType


def generate_bars(rows: int, seed: int) -> list[MarketBar]:
    if rows < 60:
        raise ValueError("at least 60 rows are recommended for a moving-average demonstration")
    rng = random.Random(seed)
    timestamp = datetime(2025, 1, 1, tzinfo=UTC)
    close = 100.0
    bars: list[MarketBar] = []
    index = 0
    while len(bars) < rows:
        if timestamp.weekday() < 5:
            # Synthetic regimes are deliberately simplistic and are not a market model.
            drift = 0.0007 if index < rows // 3 or index >= 2 * rows // 3 else -0.0004
            daily_return = drift + rng.gauss(0.0, 0.012)
            open_price = close * (1.0 + rng.gauss(0.0, 0.002))
            close = max(1.0, close * (1.0 + daily_return))
            high = max(open_price, close) * (1.0 + abs(rng.gauss(0.002, 0.001)))
            low = min(open_price, close) * (1.0 - abs(rng.gauss(0.002, 0.001)))
            bars.append(MarketBar(
                instrument_id="SIM-EQUITY", asset_class=AssetClass.EQUITY,
                venue="SYNTHETIC_SIMULATOR", timestamp=timestamp, timeframe="1d",
                open=Decimal(f"{open_price:.6f}"), high=Decimal(f"{high:.6f}"),
                low=Decimal(f"{low:.6f}"), close=Decimal(f"{close:.6f}"),
                volume=Decimal(str(rng.randint(100_000, 2_000_000))),
                volume_unit="synthetic_units", currency="USD",
                volume_type=VolumeType.TRADED, source="synthetic_simulation_not_market_data",
                adjustment="unadjusted_synthetic",
            ))
            index += 1
        timestamp += timedelta(days=1)
    return bars


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=260)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--output", default="datasets/synthetic_equity.csv")
    args = parser.parse_args()
    bars = generate_bars(args.rows, args.seed)
    write_bars(args.output, bars)
    print(f"Generated {len(bars)} SYNTHETIC observations at {args.output}; not real market data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
