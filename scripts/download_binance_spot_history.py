"""Download a date-bounded Binance Spot history snapshot into ignored local storage.

Example:
    python -m scripts.download_binance_spot_history --symbol BTCUSDT --interval 1d
        --start 2020-01-01T00:00:00Z --end 2026-01-01T00:00:00Z
"""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from atlas_quant.data.binance_history import BASE_URL, fetch_binance_spot_history
from atlas_quant.data.csv_provider import write_bars
from atlas_quant.data.dataset_manifest import create_dataset_manifest, verify_dataset_manifest
from atlas_quant.data.validation import validate_bars


def _parse_datetime(value: str, field_name: str) -> datetime:
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"{field_name} must be an ISO-8601 timestamp"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError(f"{field_name} must include a timezone")
    return parsed.astimezone(UTC)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download paginated public Binance Spot candles to ignored local storage."
    )
    parser.add_argument("--symbol", default="BTCUSDT", help="Venue symbol, e.g. BTCUSDT")
    parser.add_argument("--quote", default="USDT", help="Quote asset suffix (default: USDT)")
    parser.add_argument("--interval", default="1d", help="Binance interval (default: 1d)")
    parser.add_argument("--start", required=True, help="Inclusive UTC ISO timestamp")
    parser.add_argument("--end", required=True, help="Exclusive UTC ISO timestamp")
    parser.add_argument(
        "--output",
        help="Output CSV; defaults to .atlas/datasets/<SYMBOL>-<INTERVAL>.csv",
    )
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--max-pages", type=int, default=10_000)
    parser.add_argument(
        "--overwrite", action="store_true", help="Replace an existing local CSV snapshot"
    )
    return parser


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    try:
        start = _parse_datetime(args.start, "start")
        end = _parse_datetime(args.end, "end")
        symbol = args.symbol.strip().upper()
        output = Path(args.output) if args.output else (
            Path(".atlas/datasets") / f"{symbol}-{args.interval}.csv"
        )
        if output.exists() and not args.overwrite:
            parser.error(f"{output} already exists; pass --overwrite to replace it")

        bars = fetch_binance_spot_history(
            symbol,
            quote_asset=args.quote,
            interval=args.interval,
            start=start,
            end=end,
            timeout=args.timeout,
            max_pages=args.max_pages,
        )
        validation = validate_bars(bars)
        if not validation.is_valid:
            codes = sorted({issue.code for issue in validation.issues})
            raise ValueError(f"downloaded candles failed canonical validation: {codes}")

        output.parent.mkdir(parents=True, exist_ok=True)
        write_bars(output, bars)
        manifest = create_dataset_manifest(
            output,
            bars,
            provider="Binance Spot public market-data API",
            endpoint=BASE_URL,
            retrieved_at=datetime.now(UTC),
            request_parameters={
                "symbol": symbol,
                "interval": args.interval,
                "start": start.isoformat(),
                "end_exclusive": end.isoformat(),
            },
            corporate_action_coverage="not_applicable_crypto_spot",
        )
        verified = verify_dataset_manifest(output)
        print(json.dumps({
            "status": "downloaded_and_verified",
            "path": str(output),
            "manifest_path": str(output.with_name(f"{output.name}.manifest.json")),
            "instrument_id": bars[0].instrument_id,
            "venue": bars[0].venue,
            "interval": args.interval,
            "rows": len(bars),
            "start_timestamp": bars[0].timestamp.isoformat(),
            "end_timestamp": bars[-1].timestamp.isoformat(),
            "sha256": verified.sha256,
            "data_rights_status": manifest.data_rights_status,
            "data_rights_note": (
                "Unverified by Atlas. Review current Binance dataset terms before "
                "any use beyond your own permitted personal trading/research."
            ),
        }, indent=2, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(2, f"atlas-data: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
