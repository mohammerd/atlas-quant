"""Deterministic market-data coverage summaries."""
from __future__ import annotations
from collections import defaultdict
from datetime import timezone
from atlas_quant.models import MarketBar

def build_market_report(bars: list[MarketBar]) -> str:
    if not bars:
        return "No bars found."
    grouped: dict[str, list[MarketBar]] = defaultdict(list)
    for bar in bars:
        grouped[bar.asset_class.value].append(bar)
    lines = [
        "ATLAS MARKET DATA REPORT",
        "Coverage only; not a ranking of expected returns or halal status.",
        f"Total observations: {len(bars)}", "",
    ]
    for asset_class in sorted(grouped):
        group = grouped[asset_class]
        stamps = [bar.timestamp.astimezone(timezone.utc) for bar in group]
        lines.extend([
            f"{asset_class.upper()}: {len(group)} observations",
            f"  instruments: {', '.join(sorted({b.instrument_id for b in group}))}",
            f"  venues: {', '.join(sorted({b.venue for b in group}))}",
            f"  sources: {', '.join(sorted({b.source for b in group}))}",
            f"  volume types: {', '.join(sorted({b.volume_type.value for b in group}))}",
            f"  UTC range: {min(stamps).isoformat()} to {max(stamps).isoformat()}", "",
        ])
    lines.append("Data coverage does not imply permission to transact.")
    return "\n".join(lines)
