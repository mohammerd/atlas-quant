"""Command-line interface for Project Atlas research workflows."""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections.abc import Sequence
from dataclasses import asdict, fields, is_dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path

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
    read_dataset_manifest,
    verify_dataset_manifest,
)
from atlas_quant.data.reporting import build_market_report
from atlas_quant.data.spot_history_quality import evaluate_binance_spot_history
from atlas_quant.data.readiness import evaluate_us_daily_equity_readiness
from atlas_quant.data.readiness_evidence import read_us_equity_readiness_evidence
from atlas_quant.data.validation import validate_bars
from atlas_quant.data.parquet_store import (
    read_bars_parquet,
    read_parquet_metadata,
    sha256_file,
    write_bars_parquet,
)
from atlas_quant.data.duckdb_analytics import profile_parquet
from atlas_quant.data.research_input import load_research_input
from atlas_quant.demo import run_demo
from atlas_quant.compliance.policy import ReviewStatus, ShariahReview
from atlas_quant.models import AssetClass, MarketBar
from atlas_quant.paper.ledger import PaperLedger
from atlas_quant.paper.observation import (
    run_forward_equity_observation,
    verify_observation_log,
)
from atlas_quant.paper.risk import RiskConfig
from atlas_quant.paper.strategy_runner import PaperSimulationConfig, run_paper_strategy
from atlas_quant.research.backtest import BacktestConfig, EquityPoint, run_backtest
from atlas_quant.research.strategies import BuyAndHold, MovingAverageTrend
from atlas_quant.research.portfolio import (
    PortfolioConfig,
    PortfolioEquityPoint,
    run_portfolio_backtest,
)
from atlas_quant.research.run_store import (
    persist_experiment_run,
    persist_portfolio_experiment_run,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atlas", description="Project Atlas research CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run local research-only compliance demo")

    agent = sub.add_parser("agent", help="Run a local Atlas specialist agent")
    agent_commands = agent.add_subparsers(dest="agent_command", required=True)
    agent_run = agent_commands.add_parser(
        "run", help="Run one specialist agent with registered workspace tools"
    )
    agent_run.add_argument(
        "--role",
        required=True,
        choices=["scout", "quant", "research", "trader", "portfolio", "audit"],
    )
    agent_run.add_argument("--task", required=True, help="Natural-language task for the agent")
    agent_run.add_argument(
        "--datasets-dir",
        default=os.environ.get("ATLAS_AGENT_DATASETS_DIR", "datasets"),
        help="Host-managed directory of approved CSV/Parquet datasets",
    )
    agent_run.add_argument(
        "--ledger",
        default=os.environ.get("ATLAS_AGENT_LEDGER_PATH", ".atlas/paper-ledger.sqlite3"),
    )
    agent_run.add_argument(
        "--run-dir",
        default=os.environ.get("ATLAS_AGENT_RUN_DIR", ".atlas/runs"),
    )
    agent_run.add_argument(
        "--shariah-reviews",
        help="Trusted operator-managed exact-instrument Shariah review JSON",
    )

    data = sub.add_parser("data", help="Market-data utilities")
    commands = data.add_subparsers(dest="data_command", required=True)
    for name, help_text in (("validate", "Validate canonical OHLC CSV or Parquet"), ("report", "Summarize CSV or Parquet coverage")):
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

    spot_history = commands.add_parser(
        "check-binance-history",
        help="Check fixed-interval Binance Spot history coverage against its verified manifest",
    )
    spot_history.add_argument("--input", required=True, help="Date-bounded Binance Spot CSV")
    spot_history.add_argument(
        "--as-of", help="Evaluation timestamp; defaults to current UTC time"
    )

    us_readiness = commands.add_parser(
        "check-us-equity-readiness",
        help="Check a US daily-equity dataset against its verified evidence bundle",
    )
    us_readiness.add_argument("--input", required=True, help="Canonical US equity CSV")
    us_readiness.add_argument(
        "--evidence", required=True, help="Versioned US equity readiness evidence JSON"
    )
    us_readiness.add_argument(
        "--as-of",
        help="ISO-8601 evaluation time; defaults to current UTC time",
    )

    inventory = commands.add_parser(
        "inventory", help="Build a metadata-only inventory of local canonical CSV and Atlas Parquet datasets"
    )
    inventory.add_argument("--root", default="datasets", help="Directory to scan recursively")
    inventory.add_argument(
        "--output", default=".atlas/dataset-inventory.json", help="JSON inventory output path"
    )
    inventory.add_argument("--max-files", type=int, default=1000)

    export_parquet = commands.add_parser(
        "export-parquet", help="Convert a validated canonical CSV dataset into Parquet"
    )
    export_parquet.add_argument("--input", required=True, help="Source canonical Atlas CSV")
    export_parquet.add_argument("--output", required=True, help="Destination Parquet file")
    export_parquet.add_argument(
        "--overwrite", action="store_true", help="Replace an existing Parquet snapshot"
    )

    validate_parquet = commands.add_parser(
        "validate-parquet", help="Validate an Atlas Parquet schema and all market bars"
    )
    validate_parquet.add_argument("--input", required=True)

    profile_parquet_command = commands.add_parser(
        "profile-parquet", help="Profile Parquet datasets with DuckDB"
    )
    profile_parquet_command.add_argument("--input", required=True)

    research = sub.add_parser("research", help="Quantitative research utilities")
    research_commands = research.add_subparsers(dest="research_command", required=True)
    backtest = research_commands.add_parser("backtest", help="Run long-only baseline vs buy-and-hold")
    backtest.add_argument("--input", required=True, help="Canonical Atlas CSV or Parquet dataset")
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
    train.add_argument("--input", required=True, help="Canonical Atlas CSV or Parquet dataset")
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
    walk_forward.add_argument("--input", required=True, help="Canonical Atlas CSV or Parquet dataset")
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

    paper = research_commands.add_parser(
        "paper-simulate",
        help="Run a next-bar paper simulation through Shariah and risk gates",
    )
    paper.add_argument("--input", required=True, help="Canonical Atlas CSV or Parquet dataset")
    paper.add_argument("--account-id", required=True, help="Fresh local paper account identifier")
    paper.add_argument("--ledger", default=".atlas/paper-ledger.sqlite3")
    paper.add_argument(
        "--strategy", choices=("moving-average", "buy-and-hold"), default="moving-average"
    )
    paper.add_argument("--fast-window", type=int, default=20)
    paper.add_argument("--slow-window", type=int, default=50)
    paper.add_argument("--initial-cash", type=Decimal, default=Decimal("10000"))
    paper.add_argument("--fee-bps", type=Decimal, default=Decimal("5"))
    paper.add_argument("--slippage-bps", type=Decimal, default=Decimal("5"))
    paper.add_argument(
        "--minimum-trade-notional", type=Decimal, default=Decimal("1")
    )
    paper.add_argument("--quantity-precision", type=int, default=8)
    paper.add_argument("--max-order-notional", type=Decimal, default=Decimal("1000"))
    paper.add_argument(
        "--max-instrument-allocation", type=Decimal, default=Decimal("0.20")
    )
    paper.add_argument("--max-gross-exposure", type=Decimal, default=Decimal("1.00"))
    paper.add_argument("--max-daily-loss", type=Decimal, default=Decimal("0.02"))
    paper.add_argument("--max-drawdown", type=Decimal, default=Decimal("0.10"))
    paper.add_argument("--max-market-data-age-seconds", type=int, default=172800)
    paper.add_argument("--max-orders-per-hour", type=int, default=8)
    paper.add_argument("--cooldown-seconds", type=int, default=30)
    paper.add_argument("--manual-halt", action="store_true")
    paper.add_argument("--manual-halt-reason")
    paper.add_argument("--shariah-reviews", help="JSON file with exact-instrument adviser review records")
    paper.add_argument(
        "--readiness-evidence",
        help="Required for US equity paper replay: versioned data-rights, calendar and corporate-action evidence JSON",
    )
    paper.add_argument("--run-dir", default=".atlas/runs")

    observe = research_commands.add_parser(
        "observe-equity",
        help="Observe forward daily equity bars and shadow strategy weights without creating orders",
    )
    observe.add_argument("--symbol", required=True, help="Equity ticker supported by Alpha Vantage")
    observe.add_argument("--currency", required=True, help="Quote currency for the equity series")
    observe.add_argument("--polls", type=int, default=3, help="Number of read-only provider snapshots (2-100)")
    observe.add_argument(
        "--interval-seconds",
        type=int,
        default=86400,
        help="Delay between snapshots; minimum 300 seconds (daily data usually needs a day)",
    )
    observe.add_argument(
        "--strategy",
        choices=("moving-average", "buy-and-hold"),
        default="moving-average",
        help="Strategy evaluated in shadow mode only; no order or gate decision is created",
    )
    observe.add_argument("--fast-window", type=int, default=20)
    observe.add_argument("--slow-window", type=int, default=50)
    observe.add_argument("--output-dir", default=".atlas/observations")
    observe.add_argument("--session-id", help="Optional unique identifier for the observation log")

    verify_observation = research_commands.add_parser(
        "verify-observation",
        help="Verify the sequence and SHA-256 hash chain of a forward observation JSONL log",
    )
    verify_observation.add_argument("--input", required=True, help="Observation JSONL record")

    portfolio = research_commands.add_parser(
        "portfolio-backtest",
        help="Backtest a fixed long-only allocation across synchronized instruments",
    )
    portfolio.add_argument(
        "--input", action="append", required=True, metavar="INSTRUMENT=PATH",
        help="Canonical CSV or Atlas Parquet input; repeat once per instrument",
    )
    portfolio.add_argument(
        "--weight", action="append", default=[], metavar="INSTRUMENT=WEIGHT",
        help="Target long-only weight; repeat per instrument; defaults to equal weights",
    )
    portfolio.add_argument("--initial-cash", type=float, default=10_000.0)
    portfolio.add_argument("--fee-bps", type=float, default=5.0)
    portfolio.add_argument("--slippage-bps", type=float, default=5.0)
    portfolio.add_argument(
        "--periods-per-year", type=int, default=252,
        help="Annualization periods; verify this against the shared market calendar",
    )
    portfolio.add_argument("--run-dir", default=".atlas/runs")

    return parser



def _json_safe(value: object) -> object:
    """Convert domain records to deterministic JSON-compatible values."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return {field.name: _json_safe(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_safe(item) for item in value]
    return value


def _parse_review_timestamp(value: object, instrument_id: str, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"Shariah review for {instrument_id} requires {field_name} as a timezone-aware ISO-8601 timestamp"
        )
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(
            f"Shariah review for {instrument_id} has an invalid {field_name} timestamp"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            f"Shariah review for {instrument_id} {field_name} must be timezone-aware"
        )
    return parsed.astimezone(UTC)


def _read_shariah_reviews(path: str | None) -> dict[str, ShariahReview]:
    """Load adviser review records. Missing file means default-deny for every asset."""
    if path is None:
        return {}
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("--shariah-reviews must contain a JSON object keyed by instrument_id")
    reviews: dict[str, ShariahReview] = {}
    for instrument_id, payload in raw.items():
        if not isinstance(instrument_id, str) or not instrument_id.strip():
            raise ValueError("Shariah review keys must be non-empty instrument identifiers")
        if not isinstance(payload, dict):
            raise ValueError(f"Shariah review for {instrument_id} must be a JSON object")
        reviewed_at = _parse_review_timestamp(
            payload.get("reviewed_at"), instrument_id, "reviewed_at"
        )
        expires_at = _parse_review_timestamp(
            payload.get("expires_at"), instrument_id, "expires_at"
        )
        try:
            status = ReviewStatus(str(payload.get("status", "unknown")))
        except ValueError as exc:
            raise ValueError(f"Shariah review for {instrument_id} has an unknown status") from exc
        reviews[instrument_id] = ShariahReview(
            instrument_id=instrument_id,
            status=status,
            reviewer=str(payload.get("reviewer", "")),
            methodology=str(payload.get("methodology", "")),
            decision_reference=str(payload.get("decision_reference", "")),
            reviewed_at=reviewed_at,
            expires_at=expires_at,
            transaction_scope=str(payload.get("transaction_scope", "spot")),
        )
    return reviews


def _run_agent(args: argparse.Namespace) -> int:
    """Run a local agent using only the operator-registered dataset catalogue."""
    from atlas_quant.agents.contracts import AgentRequest
    from atlas_quant.agents.providers import (
        OpenAICompatibleConfig,
        OpenAICompatibleProvider,
    )
    from atlas_quant.agents.runtime import AgentRuntime
    from atlas_quant.agents.services import AgentToolServices, build_agent_tool_registry

    data_root = Path(args.datasets_dir).expanduser().resolve(strict=True)
    if not data_root.is_dir():
        raise ValueError("--datasets-dir must be a directory")

    datasets: dict[str, Path] = {}
    for candidate in sorted(data_root.iterdir()):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        if candidate.suffix.casefold() not in {".csv", ".parquet"}:
            continue
        dataset_id = candidate.stem
        if dataset_id in datasets:
            raise ValueError(
                f"dataset ID collision for {dataset_id!r}; use unique CSV/Parquet basenames"
            )
        datasets[dataset_id] = candidate.resolve(strict=True)
    if not datasets:
        raise ValueError("no host-registered CSV or Parquet datasets found in --datasets-dir")

    provider = OpenAICompatibleProvider(OpenAICompatibleConfig.from_environment())
    services = AgentToolServices(
        datasets=datasets,
        ledger=PaperLedger(args.ledger),
        run_dir=args.run_dir,
        shariah_reviews=_read_shariah_reviews(args.shariah_reviews),
    )
    runtime = AgentRuntime(
        provider=provider,
        tools=build_agent_tool_registry(services),
    )
    execution = runtime.execute(
        args.role,
        AgentRequest(request_id=uuid.uuid4().hex, task=args.task),
    )
    print(json.dumps(_json_safe(execution), indent=2, allow_nan=False))
    return 0


def _run_paper_simulation(args: argparse.Namespace) -> int:
    bars, dataset_sha256, data_provenance = load_research_input(args.input)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"input data is invalid: {len(report.issues)} validation issue(s)")
    adjustment_notes = _adjustment_notes(bars)
    equity_readiness_payload = None
    corporate_actions = None

    if bars[0].asset_class is AssetClass.EQUITY:
        if Path(args.input).suffix.casefold() != ".csv":
            print(json.dumps({
                "ready_for_internal_research": False,
                "blocking_reasons": [{
                    "code": "us_equity_csv_required",
                    "message": "US equity paper replay requires a canonical CSV with a verified manifest sidecar",
                }],
                "paper_simulation_started": False,
            }, indent=2, allow_nan=False))
            return 1
        if args.readiness_evidence is None:
            print(json.dumps({
                "ready_for_internal_research": False,
                "blocking_reasons": [{
                    "code": "us_equity_readiness_evidence_missing",
                    "message": "US equity paper replay requires --readiness-evidence with current instrument, data-rights, exchange-calendar and complete corporate-action evidence",
                }],
                "paper_simulation_started": False,
            }, indent=2, allow_nan=False))
            return 1
        try:
            manifest = verify_dataset_manifest(args.input)
        except (OSError, ValueError) as exc:
            print(json.dumps({
                "ready_for_internal_research": False,
                "blocking_reasons": [{
                    "code": "dataset_manifest_not_verified",
                    "message": str(exc),
                }],
                "paper_simulation_started": False,
            }, indent=2, allow_nan=False))
            return 1
        if manifest.sha256 != dataset_sha256:
            print(json.dumps({
                "ready_for_internal_research": False,
                "blocking_reasons": [{
                    "code": "dataset_manifest_snapshot_mismatch",
                    "message": "loaded market bars do not match the verified manifest checksum",
                }],
                "paper_simulation_started": False,
            }, indent=2, allow_nan=False))
            return 1
        evidence = read_us_equity_readiness_evidence(args.readiness_evidence)
        evaluated_at = datetime.now(UTC)
        readiness = evaluate_us_daily_equity_readiness(
            bars,
            manifest,
            verified_manifest_sha256=manifest.sha256,
            instrument_reference=evidence.instrument_reference,
            calendar_coverage=evidence.calendar_coverage,
            rights_approval=evidence.rights_approval,
            corporate_actions=evidence.corporate_actions,
            as_of=evaluated_at,
        )
        equity_readiness_payload = {
            **asdict(readiness),
            "evidence_file": Path(args.readiness_evidence).name,
            "evaluated_at": evaluated_at.isoformat().replace("+00:00", "Z"),
            "evidence_authenticated": False,
        }
        if not readiness.ready_for_internal_research:
            print(json.dumps({
                "ready_for_internal_research": False,
                "blocking_reasons": _json_safe(readiness.blocking_reasons),
                "dataset_sha256": dataset_sha256,
                "corporate_action_sha256": readiness.corporate_action_sha256,
                "paper_simulation_started": False,
                "notice": (
                    "A readiness pass is limited to internal research and is not a "
                    "Shariah approval or live-execution authorization."
                ),
            }, indent=2, allow_nan=False))
            return 1
        corporate_actions = evidence.corporate_actions
    elif args.readiness_evidence is not None:
        raise ValueError("--readiness-evidence is only valid for US equity paper replay")

    if args.strategy == "moving-average":
        strategy = MovingAverageTrend(
            fast_window=args.fast_window,
            slow_window=args.slow_window,
        )
    else:
        strategy = BuyAndHold()

    fee_bps = args.fee_bps
    slippage_bps = args.slippage_bps
    risk = RiskConfig(
        max_order_notional_base=args.max_order_notional,
        max_instrument_allocation_ratio=args.max_instrument_allocation,
        max_gross_exposure_ratio=args.max_gross_exposure,
        max_daily_loss_ratio=args.max_daily_loss,
        max_drawdown_ratio=args.max_drawdown,
        estimated_fee_bps=fee_bps + slippage_bps,
        max_market_data_age_seconds=args.max_market_data_age_seconds,
        max_orders_per_hour=args.max_orders_per_hour,
        cooldown_seconds=args.cooldown_seconds,
    )
    config = PaperSimulationConfig(
        initial_cash=args.initial_cash,
        fee_bps=fee_bps,
        slippage_bps=slippage_bps,
        minimum_trade_notional=args.minimum_trade_notional,
        quantity_precision=args.quantity_precision,
        risk_config=risk,
        manual_halt=args.manual_halt,
        manual_halt_reason=args.manual_halt_reason,
    )
    ledger = PaperLedger(args.ledger)
    simulation = run_paper_strategy(
        bars,
        strategy,
        ledger,
        account_id=args.account_id,
        reviews=_read_shariah_reviews(args.shariah_reviews),
        config=config,
        corporate_actions=corporate_actions,
    )
    final_snapshot = simulation.snapshots[-1]
    payload = {
        "research_only": True,
        "paper_only": True,
        "notice": (
            "Historical next-bar paper simulation only. No live order was sent. "
            "A software Shariah policy pass is not a fatwa or proof of permissibility. "
            "Results are not evidence of future profitability."
        ),
        "experiment": f"paper_simulation_{simulation.strategy_name}",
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
        "us_equity_readiness": equity_readiness_payload,
        "corporate_action_replay": {
            "snapshot_sha256": simulation.corporate_action_snapshot_sha256,
            "applied_event_ids": simulation.corporate_actions_applied,
            "automatic_snapshot_application": corporate_actions is not None,
        },
        "config": {
            "strategy": args.strategy,
            "strategy_version": config.strategy_version,
            "initial_cash": str(config.initial_cash),
            "fee_bps": str(config.fee_bps),
            "slippage_bps": str(config.slippage_bps),
            "minimum_trade_notional": str(config.minimum_trade_notional),
            "quantity_precision": config.quantity_precision,
            "risk_config": _json_safe(risk),
            "manual_halt": config.manual_halt,
            "shariah_review_file_supplied": args.shariah_reviews is not None,
            "ledger_file": Path(args.ledger).name,
        },
        "portfolio": {
            "ending_equity": float(final_snapshot.equity),
            "total_return": float(simulation.total_return),
            "max_drawdown": float(simulation.max_drawdown),
            "realized_pnl": float(final_snapshot.realized_pnl),
            "unrealized_pnl": float(final_snapshot.unrealized_pnl),
            "gross_exposure": float(final_snapshot.gross_exposure),
            "accepted_order_count": simulation.accepted_order_count,
            "rejected_order_count": simulation.rejected_order_count,
            "filled_order_count": simulation.filled_order_count,
            "fill_count": len(simulation.fills),
        },
        "final_snapshot": _json_safe(final_snapshot),
        "snapshots": _json_safe(simulation.snapshots),
        "orders": _json_safe(simulation.orders),
        "fills": _json_safe(simulation.fills),
        "pretrade_decisions": [
            _json_safe(decision.to_payload()) for decision in simulation.pretrade_decisions
        ],
        "target_weights": _json_safe(simulation.target_weights),
        "audit_chain_verified": simulation.audit_chain_verified,
        "execution_model": "signal_at_close_filled_at_next_bar_close",
    }
    run_record = persist_experiment_run(
        args.run_dir,
        command="paper-simulate",
        dataset_path=args.input,
        bars=bars,
        dataset_sha256=dataset_sha256,
        result=payload,
    )
    print(json.dumps({
        "run_record": run_record,
        "paper_only": True,
        "portfolio": payload["portfolio"],
        "audit_chain_verified": payload["audit_chain_verified"],
        "notice": payload["notice"],
    }, indent=2, allow_nan=False))
    return 0


def _run_forward_equity_observation(args: argparse.Namespace) -> int:
    """Run a supervised, read-only equity data observation session."""
    api_key = os.environ.get("ALPHAVANTAGE_API_KEY", "")
    if not api_key.strip():
        raise ValueError(
            "ALPHAVANTAGE_API_KEY is required for observe-equity; the key is never written to the log"
        )

    if args.strategy == "moving-average":
        strategy = MovingAverageTrend(
            fast_window=args.fast_window,
            slow_window=args.slow_window,
        )
    else:
        strategy = BuyAndHold()

    symbol_slug = "".join(
        character.lower() if character.isalnum() else "-"
        for character in args.symbol.strip()
    ).strip("-")
    session_id = args.session_id or (
        f"equity-{symbol_slug}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
    )
    record_path = Path(args.output_dir) / f"{session_id}.jsonl"

    def fetch_bars() -> Sequence[MarketBar]:
        return fetch_alpha_vantage_equity_daily(
            args.symbol,
            currency=args.currency,
            api_key=api_key,
            outputsize="compact",
        )

    summary = run_forward_equity_observation(
        fetch_bars,
        strategy,
        record_path=record_path,
        session_id=session_id,
        polls=args.polls,
        poll_interval_seconds=args.interval_seconds,
        provider="alpha_vantage_time_series_daily",
    )
    payload = summary.to_payload()
    payload.update({
        "instrument_id": args.symbol.strip().upper(),
        "currency": args.currency.strip().upper(),
        "strategy": strategy.name,
        "provider_adjustment": "unadjusted",
        "notice": (
            "Read-only shadow observation only. Target weights are not orders or investment advice. "
            "No Shariah or risk gate was evaluated, and no paper fill or live order was created. "
            "Alpha Vantage daily equity data is unadjusted; data rights and corporate-action coverage "
            "remain unverified."
        ),
    })
    print(json.dumps(payload, indent=2, allow_nan=False))
    if not summary.hash_chain_verified:
        raise RuntimeError("forward observation log failed its hash-chain verification")
    return 0


def _run_verify_observation(args: argparse.Namespace) -> int:
    verification = verify_observation_log(args.input)
    payload = {
        "input": Path(args.input).name,
        "valid": verification.valid,
        "event_count": verification.event_count,
        "last_event_hash": verification.last_event_hash,
        "error": verification.error,
        "notice": (
            "A valid hash chain detects changes to the recorded event sequence. "
            "It is local integrity evidence, not tamper-proof external storage."
        ),
    }
    print(json.dumps(payload, indent=2, allow_nan=False))
    return 0 if verification.valid else 2


def _parse_optional_timestamp(
    value: str | None, option_name: str = "--retrieved-at"
) -> datetime | None:
    if value is None:
        return None
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(f"{option_name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{option_name} must include a timezone")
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


def _run_export_parquet(args: argparse.Namespace) -> int:
    """Export one validated CSV snapshot with its source checksum and review status."""
    bars, source_sha256 = read_bars_with_checksum(args.input)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"input data is invalid: {len(report.issues)} validation issue(s)")

    source_metadata: dict[str, str] = {
        "source_csv_sha256": source_sha256,
        "source_manifest_status": "missing",
        "source_data_rights_status": "unverified",
    }
    sidecar = default_manifest_path(args.input)
    if sidecar.exists():
        manifest = verify_dataset_manifest(args.input)
        if manifest.sha256 != source_sha256:
            raise ValueError(
                "source CSV changed after it was loaded; restart the Parquet export"
            )
        source_metadata.update({
            "source_manifest_status": "verified",
            "source_manifest_sha256": sha256_file(sidecar),
            "source_provider": manifest.provider,
            "source_data_rights_status": manifest.data_rights_status,
        })

    output_sha256 = write_bars_parquet(
        args.output,
        bars,
        metadata=source_metadata,
        overwrite=args.overwrite,
    )
    print(json.dumps({
        "output": Path(args.output).as_posix(),
        "row_count": len(bars),
        "source_csv_sha256": source_sha256,
        "source_manifest_status": source_metadata["source_manifest_status"],
        "source_data_rights_status": source_metadata["source_data_rights_status"],
        "parquet_sha256": output_sha256,
        "notice": (
            "Parquet preserves the source checksum and manifest status. "
            "It does not authenticate the provider or grant market-data rights."
        ),
    }, indent=2, allow_nan=False))
    return 0


def _run_validate_parquet(args: argparse.Namespace) -> int:
    bars = read_bars_parquet(args.input)
    report = validate_bars(bars)
    metadata = read_parquet_metadata(args.input)
    print(json.dumps({
        "valid": report.is_valid,
        "row_count": report.total_rows,
        "valid_rows": report.valid_rows,
        "issue_count": len(report.issues),
        "schema_version": "atlas.market-bars.parquet.v1",
        "parquet_sha256": sha256_file(args.input),
        "source_metadata": metadata,
        "notice": (
            "Validation covers the Atlas schema and OHLCV invariants; "
            "it does not establish source authenticity, licensing or Shariah permissibility."
        ),
    }, indent=2, allow_nan=False))
    return 0 if report.is_valid else 1


def _run_profile_parquet(args: argparse.Namespace) -> int:
    print(json.dumps(profile_parquet(args.input), indent=2, allow_nan=False))
    return 0


def _read_canonical_bars(input_path: str | Path) -> list[MarketBar]:
    """Read canonical daily bars from CSV or Atlas Parquet input."""
    suffix = Path(input_path).suffix.casefold()
    if suffix == ".csv":
        return read_bars(input_path)
    if suffix == ".parquet":
        return read_bars_parquet(input_path)
    raise ValueError("market data input must be a canonical .csv or Atlas .parquet file")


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


def _run_check_us_equity_readiness(args: argparse.Namespace) -> int:
    """Run the US-equity readiness gate against one exact CSV snapshot."""
    input_path = Path(args.input)
    if input_path.suffix.casefold() != ".csv":
        raise ValueError(
            "US equity readiness currently requires a canonical CSV with a verified manifest sidecar"
        )

    bars, source_sha256 = read_bars_with_checksum(input_path)
    sidecar = default_manifest_path(input_path)
    manifest = None
    verified_manifest_sha256 = None
    manifest_error: str | None = None

    if sidecar.is_file():
        try:
            manifest = read_dataset_manifest(sidecar)
        except ValueError as exc:
            manifest_error = str(exc)
        if manifest is not None:
            try:
                verified_manifest = verify_dataset_manifest(input_path)
            except (OSError, ValueError) as exc:
                manifest_error = str(exc)
            else:
                if verified_manifest.sha256 != source_sha256:
                    manifest_error = (
                        "CSV bytes loaded for readiness differ from the verified manifest snapshot"
                    )
                else:
                    verified_manifest_sha256 = verified_manifest.sha256
    else:
        manifest_error = "dataset manifest sidecar is missing"

    evidence = read_us_equity_readiness_evidence(args.evidence)
    as_of = _parse_optional_timestamp(args.as_of, "--as-of") or datetime.now(UTC)
    report = evaluate_us_daily_equity_readiness(
        bars,
        manifest,
        verified_manifest_sha256=verified_manifest_sha256,
        instrument_reference=evidence.instrument_reference,
        calendar_coverage=evidence.calendar_coverage,
        rights_approval=evidence.rights_approval,
        corporate_actions=evidence.corporate_actions,
        as_of=as_of,
    )
    payload = asdict(report)
    payload.update({
        "dataset_file": input_path.as_posix(),
        "dataset_file_sha256": source_sha256,
        "manifest_sidecar": sidecar.as_posix(),
        "manifest_verification_error": manifest_error,
        "evidence_file": Path(args.evidence).as_posix(),
        "evaluated_at": as_of.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "notice": (
            "A passing report is limited to internal US-equity research. "
            "Evidence records are supplied claims and are not authenticated by Atlas. "
            "This command does not authorize Shariah approval, paper-ledger posting or live execution."
        ),
    })
    print(json.dumps(payload, indent=2, allow_nan=False))
    return 0 if report.ready_for_internal_research else 1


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



def _run_check_binance_spot_history(args: argparse.Namespace) -> int:
    """Check one downloaded Binance Spot CSV for complete requested candle coverage."""
    input_path = Path(args.input)
    if input_path.suffix.casefold() != ".csv":
        raise ValueError("Binance Spot history completeness requires a CSV with a verified manifest")

    bars, source_sha256 = read_bars_with_checksum(input_path)
    manifest = verify_dataset_manifest(input_path)
    if manifest.sha256 != source_sha256:
        raise ValueError("CSV bytes loaded for completeness differ from the verified manifest snapshot")

    as_of = _parse_optional_timestamp(args.as_of, "--as-of") or datetime.now(UTC)
    report = evaluate_binance_spot_history(bars, manifest, as_of=as_of)
    payload = asdict(report)
    payload.update({
        "dataset_file": input_path.as_posix(),
        "dataset_file_sha256": source_sha256,
        "manifest_sidecar": default_manifest_path(input_path).as_posix(),
        "evaluated_at": as_of.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "notice": (
            "This report checks technical integrity and fixed-interval candle coverage only. "
            "It does not verify data rights, provider authenticity, Shariah eligibility, "
            "investment suitability, paper promotion or live execution permission."
        ),
    })
    print(json.dumps(payload, indent=2, allow_nan=False))
    return 0 if report.technically_complete else 1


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


def _portfolio_equity_curve_points(
    points: Sequence[PortfolioEquityPoint],
    initial_cash: float,
    *,
    max_points: int = 1500,
) -> list[dict[str, object]]:
    """Return a deterministic bounded sample with drawdowns from the full path."""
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
    sampled: list[dict[str, object]] = []
    for index, point in enumerate(points):
        peak = max(peak, point.equity)
        if index not in selected_indices:
            continue
        entry = asdict(point)
        entry.pop("asset_returns", None)
        entry["drawdown"] = (peak - point.equity) / peak if peak > 0 else 0.0
        sampled.append(entry)
    return sampled


def _parse_portfolio_assignment(value: str, label: str) -> tuple[str, str]:
    instrument_id, separator, raw_value = value.partition("=")
    if not separator or not instrument_id.strip() or not raw_value.strip():
        raise ValueError(f"{label} must use INSTRUMENT=VALUE syntax")
    return instrument_id.strip(), raw_value.strip()


def _run_portfolio_research(args: argparse.Namespace) -> int:
    inputs: dict[str, list[MarketBar]] = {}
    dataset_records: list[dict[str, object]] = []
    provenance_records: dict[str, dict[str, object]] = {}

    if len(args.input) < 2:
        raise ValueError("portfolio-backtest requires at least two --input arguments")

    for assignment in args.input:
        instrument_id, input_path = _parse_portfolio_assignment(assignment, "--input")
        if instrument_id in inputs:
            raise ValueError(f"duplicate --input instrument: {instrument_id}")
        bars, digest, provenance = load_research_input(input_path)
        if not bars:
            raise ValueError(f"{instrument_id}: input dataset is empty")

        dataset_format = str(
            provenance.get("dataset_format")
            or Path(input_path).suffix.lstrip(".").casefold()
        )
        if dataset_format not in {"csv", "parquet"}:
            raise ValueError(f"{instrument_id}: input must be a canonical CSV or Atlas Parquet")

        inputs[instrument_id] = bars
        safe_provenance = dict(provenance)
        manifest_path = safe_provenance.get("manifest_path")
        if isinstance(manifest_path, str):
            safe_provenance["manifest_path"] = Path(manifest_path).name
        provenance_records[instrument_id] = safe_provenance
        first = bars[0]
        last = bars[-1]
        dataset_records.append({
            "instrument_id": instrument_id,
            "file_name": Path(input_path).name,
            "start_timestamp": first.timestamp.isoformat(),
            "end_timestamp": last.timestamp.isoformat(),
            "format": dataset_format,
            "sha256": digest,
            "observations": len(bars),
            "asset_class": first.asset_class.value,
            "venue": first.venue,
            "timeframe": first.timeframe,
            "currency": first.currency,
            "source": first.source,
            "adjustment": first.adjustment,
            "manifest_status": provenance.get("status", "missing"),
            "manifest_sha256": provenance.get("sha256"),
            "manifest_provider": provenance.get("provider"),
            "data_rights_status": provenance.get("data_rights_status", "unverified"),
            "embedded_source_manifest_status_claim": provenance.get(
                "embedded_source_manifest_status_claim"
            ),
            "embedded_data_rights_status_claim": provenance.get(
                "embedded_data_rights_status_claim"
            ),
        })

    target_weights: dict[str, float] | None = None
    if args.weight:
        target_weights = {}
        for assignment in args.weight:
            instrument_id, raw_weight = _parse_portfolio_assignment(assignment, "--weight")
            if instrument_id in target_weights:
                raise ValueError(f"duplicate --weight instrument: {instrument_id}")
            try:
                target_weights[instrument_id] = float(raw_weight)
            except ValueError as exc:
                raise ValueError(f"weight for {instrument_id} must be numeric") from exc

    config = PortfolioConfig(
        initial_cash=args.initial_cash,
        fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps,
        periods_per_year=args.periods_per_year,
    )
    portfolio_result = run_portfolio_backtest(
        inputs,
        weights=target_weights,
        config=config,
    )
    portfolio_payload = {
        "instruments": list(portfolio_result.instruments),
        "currency": portfolio_result.currency,
        "timeframe": portfolio_result.timeframe,
        "weights": portfolio_result.weights,
        "cash_weight": 1.0 - sum(portfolio_result.weights.values()),
        "alignment": {
            "method": "exact_utc_timestamp_intersection_no_forward_fill",
            "common_timestamps": portfolio_result.common_timestamps,
            "start_timestamp": portfolio_result.start_timestamp,
            "end_timestamp": portfolio_result.end_timestamp,
            "observations_by_instrument": portfolio_result.observations_by_instrument,
            "dropped_observations_by_instrument": (
                portfolio_result.dropped_observations_by_instrument
            ),
        },
        "metrics": asdict(portfolio_result.metrics),
        "equity_curve_source_points": len(portfolio_result.equity_curve),
        "equity_curve_display_points": min(len(portfolio_result.equity_curve), 1500),
        "equity_curve_sampling": "deterministic_evenly_spaced_with_endpoints",
        "equity_curve": _portfolio_equity_curve_points(
            portfolio_result.equity_curve,
            config.initial_cash,
        ),
    }
    payload: dict[str, object] = {
        "research_only": True,
        "notice": (
            "Historical portfolio replay only; not a recommendation, forecast, Shariah ruling "
            "or live execution. Target weights are rebalanced at every shared close. Cash earns "
            "zero, costs are estimates, and the engine does not convert currencies or model "
            "corporate actions, taxes, market impact or broker fills."
        ),
        "inputs": dataset_records,
        "data_provenance": provenance_records,
        "assumptions": asdict(config),
        "portfolio": portfolio_payload,
        "execution_model": portfolio_result.execution_model,
    }
    persist_portfolio_experiment_run(
        args.run_dir,
        datasets=dataset_records,
        config=asdict(config),
        result=payload,
    )
    print(json.dumps(payload, indent=2, allow_nan=False))
    return 0


def _run_research_backtest(args: argparse.Namespace) -> int:
    bars, dataset_sha256, data_provenance = load_research_input(args.input)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"input data is invalid: {len(report.issues)} validation issue(s)")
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
    bars, dataset_sha256, data_provenance = load_research_input(args.input)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"input data is invalid: {len(report.issues)} validation issue(s)")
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
    bars, dataset_sha256, data_provenance = load_research_input(args.input)
    report = validate_bars(bars)
    if not report.is_valid:
        raise ValueError(f"input data is invalid: {len(report.issues)} validation issue(s)")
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
        if args.command == "agent":
            return _run_agent(args)
        if args.command == "research":
            if args.research_command == "backtest":
                return _run_research_backtest(args)
            if args.research_command == "train-lightgbm":
                return _run_lightgbm_research(args)
            if args.research_command == "walk-forward-lightgbm":
                return _run_walk_forward_lightgbm(args)
            if args.research_command == "portfolio-backtest":
                return _run_portfolio_research(args)
            if args.research_command == "observe-equity":
                return _run_forward_equity_observation(args)
            if args.research_command == "verify-observation":
                return _run_verify_observation(args)
            return _run_paper_simulation(args)
        if args.data_command == "export-parquet":
            return _run_export_parquet(args)
        if args.data_command == "validate-parquet":
            return _run_validate_parquet(args)
        if args.data_command == "profile-parquet":
            return _run_profile_parquet(args)
        if args.data_command == "create-manifest":
            return _run_create_manifest(args)
        if args.data_command == "verify-manifest":
            return _run_verify_manifest(args)
        if args.data_command == "check-binance-history":
            return _run_check_binance_spot_history(args)
        if args.data_command == "check-us-equity-readiness":
            return _run_check_us_equity_readiness(args)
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
        bars = _read_canonical_bars(args.input)
        if args.data_command == "report":
            print(build_market_report(bars))
            return 0
        report = validate_bars(bars)
        print(f"Rows: {report.total_rows}; valid: {report.valid_rows}; issues: {len(report.issues)}")
        for issue in report.issues:
            row = f" row={issue.row_number}" if issue.row_number is not None else ""
            print(f"{issue.code}{row}: {issue.message}")
        return 0 if report.is_valid else 1
    except (OSError, ValueError, RuntimeError, LookupError, TypeError) as exc:
        print(f"ATLAS ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
