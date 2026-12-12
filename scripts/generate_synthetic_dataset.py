"""Generate demo-only synthetic OHLCV data; this is not market history."""
from __future__ import annotations

import argparse

from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.synthetic import generate_bars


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
