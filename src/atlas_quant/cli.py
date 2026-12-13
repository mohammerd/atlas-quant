"""Command-line interface for Project Atlas research workflows."""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime

from atlas_quant.data.alpha_vantage import (
    BASE_URL as ALPHA_VANTAGE_BASE_URL,
    fetch_alpha_vantage_equity_daily,
    fetch_alpha_vantage_fx_daily,
)
from atlas_quant.data.binance_public import (
    BASE_URL as BINANCE_PUBLIC_BASE_URL,
    fetch_binance_spot_bars,
)
from atlas_quant.data.ccxt_public import fetch_ccxt_spot_bars
from atlas_quant.data.csv_provider import read_bars, read_bars_with_checksum, write_bars
from atlas_quant.data.inventory import build_dataset_inventory, write_dataset_inventory
from atlas_quant.data.dataset_manifest import (
    create_dataset_manifest,
    default_manifest_path,
    verify_dataset_manifest,
)
from atlas_quant.data.reporting import build_market_report
from atlas_quant.data.validation import validate_bars
from atlas_quant.demo import run_demo
from atlas_quant.models import AssetClass, MarketBar
from atlas_quant.research.backtest import BacktestConfig, EquityPoint, run_backtest
from atlas_quant.research.strategies import BuyAndHold, MovingAverageTrend
from atlas_quant.research.run_store import persist_experiment_run


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atlas", description="Project Atlas research CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run local research-only compliance demo")

    data = sub.add_parser("data", help="Market-data utilities")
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

    ccxt_data = commands.add_parser(
        "fetch-ccxt", help="Fetch public OHLCV from a CCXT spot market"
    )
    ccxt_data.add_argument("--exchange", required=True, help="CCXT exchange id, e.g. kraken")
    ccxt_data.add_argument("--symbol", required=True, help="CCXT unified spot symbol, e.g. BTC/USD")
    ccxt_data.add_argument("--timeframe", default="1d")
    ccxt_data.add_argument("--limit", type=int, default=100)
    ccxt_data.add_argument("--timeout", type=float, default=20.0)
    ccxt_data.add_argument("--output", required=True)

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

    create_manifest = commands.add_parser(
        "create-manifest", help="Create a provenance sidecar for an existing CSV"
    )
    create_manifest.add_argument("--input", required=True)
    create_manifest.add_argument("--provider", required=True)
    create_manifest.add_argument("--endpoint", default="not_recorded")
    create_manifest.add_argument(
        "--retrieved-at",
        help="ISO-8601 timestamp with timezone; omit when the retrieval time is unknown",
    )
    create_manifest.add_argument(
        "--request-parameter", action="append", default=[], metavar="KEY=VALUE"
    )
    create_manifest.add_argument(
        "--corporate-action-coverage", default="not_assessed",
        help="Describe known corporate-action coverage; defaults to not_assessed",
    )

    verify_manifest = commands.add_parser(
        "verify-manifest", help="Verify the CSV against its provenance sidecar checksum"
    )
    verify_manifest.add_argument("--input", required=True)

    inventory = commands.add_parser(
        "inventory", help="Build a metadata-only inventory of local canonical CSV datasets"
    )
    inventory.add_argument("--root", default="datasets", help="Directory to scan recursively")
    inventory.add_argument(
        "--output", default=".atlas/dataset-inventory.json", help="JSON inventory output path"
    )
    inventory.add_argument("--max-files", type=int, default=1000)

    research = sub.add_parser("research", help="Quantitative research utilities")
    research_commands = research.add_subparsers(dest="research_command", required=True)
    backtest = research_commands.add_parser("backtest", help="Run long-only baseline vs buy-and-hold")
    backtest.add_argument("--input", required=True, help="Canonical Atlas OHLC CSV")
    backtest.add_argument("--run-dir", default=".atlas/runs", help="Directory for immutable run JSON artefacts")
    backtest.add_argument("--fast-window", type=int, default=20)
    backtest.add_argument("--slow-window", type=int, default=50)
    backtest.add_argument("--fee-bps", type=float, default=5.0)
    backtest.add_argument("--slippage-bps", type=float, default=5.0)
    backtest.add_argument(
        "--periods-per-year", type=int, default=None,
        help="Override annualization periods (defaults to 365 for crypto, 252 otherwise)",
    )

    train = research_commands.add_parser(
        "train-lightgbm", help="Train and evaluate a chronological next-period classifier"
    )
    train.add_argument("--input", required=True, help="Canonical Atlas OHLC CSV")
    train.add_argument("--run-dir", default=".atlas/runs", help="Directory for immutable run JSON artefacts")
    train.add_argument("--lookback", type=int, default=20)
    train.add_argument("--horizon", type=int, default=1)
    train.add_argument("--train-ratio", type=float, default=0.60)
    train.add_argument("--validation-ratio", type=float, default=0.20)
    train.add_argument("--rounds", type=int, default=200)
    train.add_argument("--early-stopping-rounds", type=int, default=20)
    train.add_argument("--seed", type=int, default=17)
    walk_forward = research_commands.add_parser(
        "walk-forward-lightgbm",
        help="Evaluate LightGBM over multiple chronological out-of-sample windows",
    )
    walk_forward.add_argument("--input", required=True, help="Canonical Atlas OHLC CSV")
    walk_forward.add_argument("--run-dir", default=".atlas/runs", help="Directory for immutable run JSON artefacts")
    walk_forward.add_argument("--lookback", type=int, default=20)
    walk_forward.add_argument("--horizon", type=int, default=1)
    walk_forward.add_argument("--initial-train-ratio", type=float, default=0.50)
    walk_forward.add_argument("--validation-ratio", type=float, default=0.15)
    walk_forward.add_argument("--test-ratio", type=float, default=0.10)
    walk_forward.add_argument("--rounds", type=int, default=200)
    walk_forward.add_argument("--early-stopping-rounds", type=int, default=20)
    walk_forward.add_argument("--min-data-in-leaf", type=int, default=10)
    walk_forward.add_argument("--seed", type=int, default=17)
    return parser


def _parse_optional_timestamp(value: str | None) -> datetime | None:
    if value is None:
        return None
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError("--retrieved-at must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("--retrieved-at must include a timezone")
    return parsed.astimezone(UTC)


def _parse_request_parameters(values: list[str]) -> dict[str, str]:
    parameters: dict[str, str] = {}
    for item in values:
        key, separator, value = item.partition("=")
        if not separator or not key.strip():
            raise ValueError("--request-parameter values must use KEY=VALUE")
        normalized_key = key.strip()
        if normalized_key in parameters:
            raise ValueError(f"duplicate request parameter: {normalized_key}")
        parameters[normalized_key] = value
    return parameters


def _manifest_payload(input_path: str, dataset_sha256: str) -> dict[str, object]:
    sidecar = default_manifest_path(input_path)
    if not sidecar.exists():
        return {
            "status": "missing",
            "manifest_path": str(sidecar),
            "warning": "No manifest found; dataset provenance and checksum are not verified.",
        }
    manifest = verify_dataset_manifest(input_path)
    if manifest.sha256 != dataset_sha256:
        raise ValueError(
            "dataset changed after it was loaded; restart the research run with a stable input file"
        )
    return {
        "status": "verified",
        "manifest_path": str(sidecar),
        "sha256": manifest.sha256,
        "provider": manifest.provider,
        "retrieved_at": manifest.retrieved_at,
        "data_rights_status": manifest.data_rights_status,
        "adjustment_policy": manifest.adjustment_policy,
        "corporate_action_coverage": manifest.corporate_action_coverage,
    }


def _adjustment_notes(bars: Sequence[MarketBar]) -> list[str]:
    notes: list[str] = []
    if bars and bars[0].asset_class is AssetClass.EQUITY:
        policies = {bar.adjustment.casefold() for bar in bars}
        if policies == {"unadjusted"}:
            notes.append(
                "Equity OHLC is unadjusted; splits and cash distributions may distort "
                "historical price/return analysis."
            )
        elif len(policies) > 1:
            notes.append("Equity bars contain mixed adjustment policies.")
        elif any("unknown" in policy for policy in policies):
            notes.append("Equity corporate-action adjustment status is unknown.")
    return notes


def _run_create_manifest(args: argparse.Namespace) -> int:
    bars = read_bars(args.input)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"input data is invalid: {len(report.issues)} validation issue(s)")
    manifest = create_dataset_manifest(
        args.input,
        bars,
        provider=args.provider,
        endpoint=args.endpoint,
        retrieved_at=_parse_optional_timestamp(args.retrieved_at),
        request_parameters=_parse_request_parameters(args.request_parameter),
        corporate_action_coverage=args.corporate_action_coverage,
    )
    print(json.dumps(asdict(manifest), indent=2, allow_nan=False))
    return 0


def _run_verify_manifest(args: argparse.Namespace) -> int:
    manifest = verify_dataset_manifest(args.input)
    print(json.dumps({
        "verified": True,
        "file_name": manifest.file_name,
        "sha256": manifest.sha256,
        "row_count": manifest.row_count,
        "provider": manifest.provider,
        "retrieved_at": manifest.retrieved_at,
        "data_rights_status": manifest.data_rights_status,
        "adjustment_policy": manifest.adjustment_policy,
        "corporate_action_coverage": manifest.corporate_action_coverage,
    }, indent=2, allow_nan=False))
    return 0



def _equity_curve_chart_points(
    points: Sequence[EquityPoint],
    initial_cash: float,
    *,
    max_points: int = 1500,
) -> list[dict[str, float | str]]:
    """Return a bounded, deterministic chart sample with full-history drawdowns."""
    if max_points < 2:
        raise ValueError("max_points must be at least 2")
    if not points:
        return []

    point_count = len(points)
    if point_count <= max_points:
        selected_indices = set(range(point_count))
    else:
        selected_indices = {
            round(slot * (point_count - 1) / (max_points - 1))
            for slot in range(max_points)
        }

    peak = initial_cash
    sampled: list[dict[str, float | str]] = []
    for index, point in enumerate(points):
        peak = max(peak, point.equity)
        if index not in selected_indices:
            continue
        drawdown = (peak - point.equity) / peak if peak > 0 else 0.0
        sampled.append({
            "timestamp": point.timestamp,
            "equity": point.equity,
            "drawdown": drawdown,
        })
    return sampled


def _run_research_backtest(args: argparse.Namespace) -> int:
    bars, dataset_sha256 = read_bars_with_checksum(args.input)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"input data is invalid: {len(report.issues)} validation issue(s)")
    data_provenance = _manifest_payload(args.input, dataset_sha256)
    adjustment_notes = _adjustment_notes(bars)
    strategy = MovingAverageTrend(fast_window=args.fast_window, slow_window=args.slow_window)
    periods_per_year = args.periods_per_year or (
        365 if bars[0].asset_class is AssetClass.CRYPTO else 252
    )
    config = BacktestConfig(
        fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps,
        periods_per_year=periods_per_year,
    )
    strategy_result = run_backtest(bars, strategy, config)
    benchmark_result = run_backtest(
        bars, BuyAndHold(), replace(config, initial_position=1.0)
    )
    payload = {
        "research_only": True,
        "notice": (
            "Historical simulation only; not a forecast, recommendation, Shariah ruling, "
            "or live execution. Cost assumptions are configurable estimates."
        ),
        "data": {
            "instrument_id": bars[0].instrument_id,
            "asset_class": bars[0].asset_class.value,
            "venue": bars[0].venue,
            "timeframe": bars[0].timeframe,
            "observations": len(bars),
            "source": bars[0].source,
            "adjustment": bars[0].adjustment,
        },
        "data_provenance": data_provenance,
        "data_adjustment_notes": adjustment_notes,
        "assumptions": asdict(config),
        "strategy": {"name": strategy_result.strategy_name, "metrics": asdict(strategy_result.metrics)},
        "buy_and_hold_benchmark": {
            "name": benchmark_result.strategy_name,
            "metrics": asdict(benchmark_result.metrics),
        },
        "equity_curves": {
            "source_points": len(strategy_result.equity_curve),
            "display_points": min(len(strategy_result.equity_curve), 1500),
            "maximum_display_points": 1500,
            "sampling_method": "evenly_spaced_source_indices_with_endpoints",
            "strategy": _equity_curve_chart_points(
                strategy_result.equity_curve, config.initial_cash
            ),
            "buy_and_hold": _equity_curve_chart_points(
                benchmark_result.equity_curve, config.initial_cash
            ),
        },
        "execution_model": strategy_result.execution_model,
    }
    persist_experiment_run(
        args.run_dir,
        command=args.research_command,
        dataset_path=args.input,
        bars=bars,
        dataset_sha256=dataset_sha256,
        result=payload,
    )
    print(json.dumps(payload, indent=2, allow_nan=False))
    if len(bars) < args.slow_window:
        print(
            f"WARNING: dataset has {len(bars)} bars, fewer than slow_window={args.slow_window}; "
            "the moving-average strategy may remain in cash throughout.",
            file=sys.stderr,
        )
    return 0


def _run_lightgbm_research(args: argparse.Namespace) -> int:
    bars, dataset_sha256 = read_bars_with_checksum(args.input)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"input data is invalid: {len(report.issues)} validation issue(s)")
    data_provenance = _manifest_payload(args.input, dataset_sha256)
    adjustment_notes = _adjustment_notes(bars)

    from atlas_quant.research.lightgbm_experiment import (
        LightGBMExperimentConfig,
        run_lightgbm_experiment,
    )

    config = LightGBMExperimentConfig(
        lookback=args.lookback,
        horizon=args.horizon,
        train_ratio=args.train_ratio,
        validation_ratio=args.validation_ratio,
        num_boost_round=args.rounds,
        early_stopping_rounds=args.early_stopping_rounds,
        seed=args.seed,
    )
    result = run_lightgbm_experiment(bars, config)
    result["data_provenance"] = data_provenance
    result["data_adjustment_notes"] = adjustment_notes
    persist_experiment_run(
        args.run_dir,
        command=args.research_command,
        dataset_path=args.input,
        bars=bars,
        dataset_sha256=dataset_sha256,
        result=result,
    )
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


def _run_walk_forward_lightgbm(args: argparse.Namespace) -> int:
    bars, dataset_sha256 = read_bars_with_checksum(args.input)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"input data is invalid: {len(report.issues)} validation issue(s)")
    data_provenance = _manifest_payload(args.input, dataset_sha256)
    adjustment_notes = _adjustment_notes(bars)

    from atlas_quant.research.walk_forward import (
        WalkForwardLightGBMConfig,
        run_walk_forward_lightgbm_experiment,
    )

    config = WalkForwardLightGBMConfig(
        lookback=args.lookback,
        horizon=args.horizon,
        initial_train_ratio=args.initial_train_ratio,
        validation_ratio=args.validation_ratio,
        test_ratio=args.test_ratio,
        num_boost_round=args.rounds,
        early_stopping_rounds=args.early_stopping_rounds,
        min_data_in_leaf=args.min_data_in_leaf,
        seed=args.seed,
    )
    result = run_walk_forward_lightgbm_experiment(bars, config)
    result["data_provenance"] = data_provenance
    result["data_adjustment_notes"] = adjustment_notes
    persist_experiment_run(
        args.run_dir,
        command=args.research_command,
        dataset_path=args.input,
        bars=bars,
        dataset_sha256=dataset_sha256,
        result=result,
    )
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    if args.command == "demo":
        print(run_demo())
        return 0
    try:
        if args.command == "research":
            if args.research_command == "backtest":
                return _run_research_backtest(args)
            if args.research_command == "train-lightgbm":
                return _run_lightgbm_research(args)
            return _run_walk_forward_lightgbm(args)
        if args.data_command == "create-manifest":
            return _run_create_manifest(args)
        if args.data_command == "verify-manifest":
            return _run_verify_manifest(args)
        if args.data_command == "inventory":
            inventory_payload = build_dataset_inventory(args.root, max_files=args.max_files)
            destination = write_dataset_inventory(inventory_payload, args.output)
            print(json.dumps({
                "output": destination.as_posix(),
                "dataset_count": inventory_payload["dataset_count"],
                "summary": inventory_payload["summary"],
                "truncated": inventory_payload["truncated"],
            }, indent=2, allow_nan=False))
            return 0
        if args.data_command == "fetch-binance":
            bars = fetch_binance_spot_bars(
                args.symbol, quote_asset=args.quote, interval=args.interval, limit=args.limit
            )
            write_bars(args.output, bars)
            manifest = create_dataset_manifest(
                args.output,
                bars,
                provider="binance_public_spot",
                endpoint=BINANCE_PUBLIC_BASE_URL,
                retrieved_at=datetime.now(UTC),
                request_parameters={
                    "symbol": args.symbol.strip().upper(),
                    "interval": args.interval,
                    "limit": str(args.limit),
                },
                corporate_action_coverage="not_assessed",
            )
            print(
                f"Fetched {len(bars)} public Binance spot bars into {args.output}; "
                f"manifest: {default_manifest_path(args.output)} "
                f"(sha256={manifest.sha256})"
            )
            return 0
        if args.data_command == "fetch-ccxt":
            bars = fetch_ccxt_spot_bars(
                args.exchange,
                args.symbol,
                timeframe=args.timeframe,
                limit=args.limit,
                timeout=args.timeout,
            )
            report = validate_bars(bars)
            if not report.is_valid:
                raise ValueError(
                    f"CCXT returned invalid market data: {len(report.issues)} validation issue(s)"
                )
            write_bars(args.output, bars)
            exchange_id = args.exchange.strip().lower()
            manifest = create_dataset_manifest(
                args.output,
                bars,
                provider=f"ccxt_{exchange_id}_spot",
                endpoint="exchange_public_market_data_api",
                retrieved_at=datetime.now(UTC),
                request_parameters={
                    "symbol": args.symbol.strip(),
                    "timeframe": args.timeframe.strip(),
                    "limit": str(args.limit),
                },
                corporate_action_coverage="not_applicable",
            )
            print(
                f"Fetched {len(bars)} public {exchange_id} spot bars into {args.output}; "
                f"manifest: {default_manifest_path(args.output)} "
                f"(sha256={manifest.sha256})"
            )
            return 0
        if args.data_command in {"fetch-av-equity", "fetch-av-fx"}:
            key = os.environ.get("ALPHAVANTAGE_API_KEY", "")
            if args.data_command == "fetch-av-equity":
                bars = fetch_alpha_vantage_equity_daily(
                    args.symbol, currency=args.currency, api_key=key, outputsize=args.outputsize
                )
                request_parameters = {
                    "function": "TIME_SERIES_DAILY",
                    "symbol": args.symbol.strip().upper(),
                    "outputsize": args.outputsize,
                    "datatype": "csv",
                }
                corporate_action_coverage = "not_included_unadjusted_ohlcv"
            else:
                bars = fetch_alpha_vantage_fx_daily(
                    args.base, args.quote, api_key=key, outputsize=args.outputsize
                )
                request_parameters = {
                    "function": "FX_DAILY",
                    "from_symbol": args.base.strip().upper(),
                    "to_symbol": args.quote.strip().upper(),
                    "outputsize": args.outputsize,
                }
                corporate_action_coverage = "not_applicable"
            write_bars(args.output, bars)
            manifest = create_dataset_manifest(
                args.output,
                bars,
                provider="alpha_vantage",
                endpoint=ALPHA_VANTAGE_BASE_URL,
                retrieved_at=datetime.now(UTC),
                request_parameters=request_parameters,
                corporate_action_coverage=corporate_action_coverage,
            )
            print(
                f"Fetched {len(bars)} Alpha Vantage bars into {args.output}; "
                f"manifest: {default_manifest_path(args.output)} "
                f"(sha256={manifest.sha256})"
            )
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
        print(f"ATLAS ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
