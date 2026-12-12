"""Command-line interface for Project Atlas Phase 1."""
from __future__ import annotations
import argparse
import os
import sys
from atlas_quant.data.alpha_vantage import fetch_alpha_vantage_equity_daily, fetch_alpha_vantage_fx_daily
from atlas_quant.data.binance_public import fetch_binance_spot_bars
from atlas_quant.data.csv_provider import read_bars, write_bars
from atlas_quant.data.reporting import build_market_report
from atlas_quant.data.validation import validate_bars
from atlas_quant.demo import run_demo

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atlas", description="Project Atlas research CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run local research-only compliance demo")
    data = sub.add_parser("data", help="Market data utilities")
    commands = data.add_subparsers(dest="data_command", required=True)
    for name, help_text in (("validate", "Validate canonical OHLC CSV"), ("report", "Summarize coverage")):
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("--input", required=True)
    binance = commands.add_parser("fetch-binance", help="Fetch public Binance spot candles")
    binance.add_argument("--symbol", required=True)
    binance.add_argument("--quote", default="USDT")
    binance.add_argument("--interval", default="1d")
    binance.add_argument("--limit", type=int, default=100)
    binance.add_argument("--output", required=True)
    equity = commands.add_parser("fetch-av-equity", help="Fetch Alpha Vantage daily equity data")
    equity.add_argument("--symbol", required=True)
    equity.add_argument("--currency", required=True)
    equity.add_argument("--outputsize", choices=["compact", "full"], default="compact")
    equity.add_argument("--output", required=True)
    fx = commands.add_parser("fetch-av-fx", help="Fetch Alpha Vantage daily FX data")
    fx.add_argument("--base", required=True)
    fx.add_argument("--quote", required=True)
    fx.add_argument("--outputsize", choices=["compact", "full"], default="compact")
    fx.add_argument("--output", required=True)
    return parser

def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    if args.command == "demo":
        print(run_demo())
        return 0
    try:
        if args.data_command == "fetch-binance":
            bars = fetch_binance_spot_bars(args.symbol, quote_asset=args.quote, interval=args.interval, limit=args.limit)
            write_bars(args.output, bars)
            print(f"Fetched {len(bars)} public Binance spot bars into {args.output}")
            return 0
        if args.data_command in {"fetch-av-equity", "fetch-av-fx"}:
            key = os.environ.get("ALPHAVANTAGE_API_KEY", "")
            if args.data_command == "fetch-av-equity":
                bars = fetch_alpha_vantage_equity_daily(args.symbol, currency=args.currency, api_key=key, outputsize=args.outputsize)
            else:
                bars = fetch_alpha_vantage_fx_daily(args.base, args.quote, api_key=key, outputsize=args.outputsize)
            write_bars(args.output, bars)
            print(f"Fetched {len(bars)} Alpha Vantage bars into {args.output}")
            return 0
        bars = read_bars(args.input)
        if args.data_command == "report":
            print(build_market_report(bars))
            return 0
        report = validate_bars(bars)
        print(f"Rows: {report.total_rows}; valid: {report.valid_rows}; issues: {len(report.issues)}")
        for issue in report.issues:
            row = f" row={issue.row_number}" if issue.row_number is not None else ""
            print(f"{issue.code}{row}: {issue.message}")
        return 0 if report.is_valid else 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"DATA ERROR: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
