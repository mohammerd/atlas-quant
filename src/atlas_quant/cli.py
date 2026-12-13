"""Command-line interface for Project Atlas research workflows."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path

from atlas_quant.compliance.policy import Side, TradeProposal, TransactionKind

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
from atlas_quant.paper.contracts import PaperOrder, PaperOrderStatus
from atlas_quant.paper.ledger import PaperLedger
from atlas_quant.paper.strategy import PaperStrategyRunner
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

    paper = sub.add_parser("paper", help="Paper-only portfolio and strategy proposals")
    paper_commands = paper.add_subparsers(dest="paper_command", required=True)
    account_create = paper_commands.add_parser(
        "account-create", help="Create a local paper account with opening cash"
    )
    account_create.add_argument("--database", default=".atlas/paper.sqlite")
    account_create.add_argument("--account-id", required=True)
    account_create.add_argument("--base-currency", required=True)
    account_create.add_argument("--opening-cash", required=True, type=_positive_decimal)

    paper_propose = paper_commands.add_parser(
        "propose", help="Create a strategy intent pending independent review"
    )
    paper_propose.add_argument("--database", default=".atlas/paper.sqlite")
    paper_propose.add_argument("--account-id", required=True)
    paper_propose.add_argument("--input", required=True, help="Canonical Atlas OHLC CSV")
    paper_propose.add_argument(
        "--strategy", choices=("moving-average", "buy-and-hold"), default="moving-average"
    )
    paper_propose.add_argument("--strategy-version", required=True)
    paper_propose.add_argument("--fast-window", type=int, default=20)
    paper_propose.add_argument("--slow-window", type=int, default=50)
    paper_propose.add_argument(
        "--minimum-trade-notional", type=_nonnegative_decimal, default=Decimal("1")
    )
    paper_propose.add_argument(
        "--fx-rate", action="append", default=[], metavar="CURRENCY=BASE_CURRENCY_RATE"
    )

    dashboard_export = paper_commands.add_parser(
        "dashboard-export", help="Write a sanitized local dashboard snapshot for one paper account"
    )
    dashboard_export.add_argument("--database", default=".atlas/paper.sqlite")
    dashboard_export.add_argument("--account-id", required=True)
    dashboard_export.add_argument("--output", default=".atlas/paper-dashboard.json")
    dashboard_export.add_argument(
        "--fx-rate", action="append", default=[], metavar="CURRENCY=BASE_CURRENCY_RATE"
    )

    return parser


def _positive_decimal(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("value must be a decimal number") from exc
    if not result.is_finite() or result <= 0:
        raise argparse.ArgumentTypeError("value must be finite and greater than zero")
    return result


def _nonnegative_decimal(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("value must be a decimal number") from exc
    if not result.is_finite() or result < 0:
        raise argparse.ArgumentTypeError("value must be finite and non-negative")
    return result


def _parse_fx_rates(values: list[str]) -> dict[str, Decimal]:
    rates: dict[str, Decimal] = {}
    for item in values:
        currency, separator, raw_rate = item.partition("=")
        normalized = currency.strip().upper()
        if not separator or not normalized:
            raise ValueError("--fx-rate values must use CURRENCY=BASE_CURRENCY_RATE")
        if normalized in rates:
            raise ValueError(f"duplicate FX rate for {normalized}")
        try:
            rate = Decimal(raw_rate.strip())
        except InvalidOperation as exc:
            raise ValueError(f"invalid FX rate for {normalized}") from exc
        if not rate.is_finite() or rate <= 0:
            raise ValueError(f"FX rate for {normalized} must be finite and positive")
        rates[normalized] = rate
    return rates


def _run_paper_account_create(args: argparse.Namespace) -> int:
    ledger = PaperLedger(args.database)
    now = datetime.now(UTC)
    created = ledger.create_account(
        args.account_id,
        base_currency=args.base_currency.strip().upper(),
        opening_cash={args.base_currency.strip().upper(): args.opening_cash},
        created_at=now,
    )
    print(json.dumps({
        "paper_only": True,
        "account_id": args.account_id,
        "base_currency": args.base_currency.strip().upper(),
        "opening_cash": str(args.opening_cash),
        "created": created,
        "database": args.database,
        "notice": "Local paper account only; no brokerage or exchange account is connected.",
    }, indent=2, allow_nan=False))
    return 0


def _run_paper_propose(args: argparse.Namespace) -> int:
    bars, dataset_sha256 = read_bars_with_checksum(args.input)
    validation = validate_bars(bars)
    if not validation.is_valid:
        raise ValueError(
            f"market data failed validation: {len(validation.issues)} issue(s)"
        )
    if not bars:
        raise ValueError("market data contains no bars")

    latest = bars[-1]
    now = datetime.now(UTC)
    if latest.timestamp > now:
        raise ValueError("latest market-data bar is dated in the future")
    provenance = _manifest_payload(args.input, dataset_sha256)

    ledger = PaperLedger(args.database)
    for position in ledger.get_positions(args.account_id):
        if position.instrument_id == latest.instrument_id:
            ledger.mark_to_market(
                args.account_id,
                latest.instrument_id,
                price=latest.close,
                marked_at=latest.timestamp,
            )
            break

    snapshot_fingerprint = sha256(
        f"{args.account_id}|{dataset_sha256}|{latest.timestamp.isoformat()}".encode()
    ).hexdigest()[:20]
    snapshot = ledger.get_portfolio_snapshot(
        args.account_id,
        snapshot_id=f"snapshot-{snapshot_fingerprint}",
        captured_at=now,
        fx_rates=_parse_fx_rates(args.fx_rate),
    )

    if args.strategy == "moving-average":
        strategy = MovingAverageTrend(
            fast_window=args.fast_window,
            slow_window=args.slow_window,
        )
        strategy_id = "moving_average_trend"
        strategy_config: dict[str, object] = {
            "fast_window": args.fast_window,
            "slow_window": args.slow_window,
        }
    else:
        strategy = BuyAndHold()
        strategy_id = "buy_and_hold"
        strategy_config = {}

    runner = PaperStrategyRunner(
        strategy,
        strategy_id=strategy_id,
        strategy_version=args.strategy_version,
        minimum_trade_notional=args.minimum_trade_notional,
    )
    proposal_template = TradeProposal(
        instrument_id=latest.instrument_id,
        asset_class=latest.asset_class,
        side=Side.BUY,
        transaction_kind=TransactionKind.SPOT,
        cash_funded=True,
    )
    result = runner.propose(
        bars,
        snapshot,
        proposal_template=proposal_template,
    )

    order_payload: dict[str, object] | None = None
    intent_payload: dict[str, object] | None = None
    if result.intent is not None:
        intent = result.intent
        order_id = f"order-{intent.intent_id.removeprefix('intent-')}"
        existing = ledger.get_order(args.account_id, order_id)
        created = False
        if existing is None:
            order = PaperOrder(
                order_id=order_id,
                intent=intent,
                status=PaperOrderStatus.PENDING_REVIEW,
                submitted_at=now,
                updated_at=now,
            )
            created = ledger.record_order(args.account_id, order)
            existing = ledger.get_order(args.account_id, order_id)
        elif existing.intent != intent:
            raise RuntimeError("deterministic intent ID conflicts with an existing paper order")

        intent_payload = {
            "intent_id": intent.intent_id,
            "signal_id": intent.signal_id,
            "instrument_id": intent.proposal.instrument_id,
            "asset_class": intent.proposal.asset_class.value,
            "side": intent.proposal.side.value,
            "transaction_kind": intent.proposal.transaction_kind.value,
            "quantity": str(intent.quantity),
            "quote_currency": intent.quote_currency,
            "reference_price": str(intent.reference_price),
            "proposed_at": intent.proposed_at.isoformat(),
            "strategy_id": intent.strategy_id,
            "strategy_version": intent.strategy_version,
        }
        order_payload = {
            "order_id": order_id,
            "status": existing.status.value if existing is not None else "pending_review",
            "created": created,
        }

    payload = {
        "paper_only": True,
        "execution_enabled": False,
        "research_only": True,
        "account_id": args.account_id,
        "database": args.database,
        "dataset": {
            "file_name": args.input,
            "sha256": dataset_sha256,
            "observations": len(bars),
            "instrument_id": latest.instrument_id,
            "asset_class": latest.asset_class.value,
            "venue": latest.venue,
            "timeframe": latest.timeframe,
            "quote_currency": latest.currency,
            "latest_bar_at": latest.timestamp.isoformat(),
            "source": latest.source,
            "adjustment": latest.adjustment,
            "volume_type": latest.volume_type.value,
            "adjustment_notes": _adjustment_notes(bars),
            "provenance": provenance,
        },
        "strategy": {
            "strategy_id": strategy_id,
            "strategy_version": args.strategy_version,
            "configuration": strategy_config,
        },
        "proposal": {
            "action": result.action.value,
            "current_weight": str(result.current_weight),
            "target_weight": str(result.target_weight),
            "notional_delta": str(result.notional_delta),
            "reason": result.reason,
        },
        "intent": intent_payload,
        "paper_order": order_payload,
        "pretrade": {
            "risk_evaluation": "not_run",
            "shariah_evaluation": "not_run",
            "status": "pending_review" if intent_payload is not None else "no_order_proposed",
        },
        "notice": (
            "This command records a paper order proposal only. No fill is created. "
            "A separate risk decision and current Shariah review evidence are required "
            "before the ledger can accept an order."
        ),
    }
    print(json.dumps(payload, indent=2, allow_nan=False))
    return 0


def _run_paper_dashboard_export(args: argparse.Namespace) -> int:
    ledger = PaperLedger(args.database)
    generated_at = datetime.now(UTC)
    fx_rates = _parse_fx_rates(args.fx_rate)
    snapshot = ledger.get_portfolio_snapshot(
        args.account_id,
        snapshot_id=f"dashboard-{generated_at.strftime('%Y%m%dT%H%M%SZ')}",
        captured_at=generated_at,
        fx_rates=fx_rates,
    )

    orders_payload: list[dict[str, object]] = []
    for order in ledger.get_orders(args.account_id, limit=100):
        pretrade = ledger.get_pretrade_decision_payload(args.account_id, order.order_id)
        risk = pretrade.get("risk", {}) if isinstance(pretrade, dict) else {}
        compliance = pretrade.get("compliance", {}) if isinstance(pretrade, dict) else {}
        review = pretrade.get("review") if isinstance(pretrade, dict) else None
        intent = order.intent
        orders_payload.append({
            "order_id": order.order_id,
            "intent_id": intent.intent_id,
            "instrument_id": intent.proposal.instrument_id,
            "asset_class": intent.proposal.asset_class.value,
            "side": intent.proposal.side.value,
            "transaction_kind": intent.proposal.transaction_kind.value,
            "quantity": str(intent.quantity),
            "quote_currency": intent.quote_currency,
            "reference_price": (
                str(intent.reference_price) if intent.reference_price is not None else None
            ),
            "strategy_id": intent.strategy_id,
            "strategy_version": intent.strategy_version,
            "submitted_at": order.submitted_at.isoformat(),
            "updated_at": order.updated_at.isoformat(),
            "status": order.status.value,
            "filled_quantity": str(order.filled_quantity),
            "average_fill_price": (
                str(order.average_fill_price)
                if order.average_fill_price is not None
                else None
            ),
            "rejection_code": order.rejection_code,
            "pretrade_allowed": pretrade.get("allowed") if isinstance(pretrade, dict) else None,
            "risk_outcome": risk.get("outcome", "not_evaluated"),
            "risk_rejection_codes": risk.get("rejection_codes", []),
            "shariah_passed": (
                compliance.get("policy_checks_passed")
                if isinstance(compliance, dict)
                else None
            ),
            "shariah_review_status": (
                review.get("status", "not_recorded")
                if isinstance(review, dict)
                else "not_recorded"
            ),
            "pretrade_rejection_code": (
                pretrade.get("rejection_code") if isinstance(pretrade, dict) else None
            ),
        })

    cash_payload = [
        {
            "currency": item.currency,
            "settled": str(item.settled_amount),
            "reserved": str(item.reserved_amount),
            "available": str(item.available_amount),
        }
        for item in snapshot.cash_balances
    ]
    positions_payload = [
        {
            "instrument_id": item.instrument_id,
            "asset_class": item.asset_class.value,
            "quantity": str(item.quantity),
            "average_entry_price": str(item.average_entry_price),
            "mark_price": str(item.mark_price),
            "quote_currency": item.quote_currency,
            "market_value": str(item.market_value),
            "unrealized_pnl": str(item.unrealized_pnl),
            "marked_at": item.marked_at.isoformat(),
        }
        for item in snapshot.positions
    ]
    fills = ledger.get_fills(args.account_id)
    payload: dict[str, object] = {
        "schema_version": "atlas.paper-dashboard.v1",
        "generated_at": generated_at.isoformat(),
        "paper_only": True,
        "execution_enabled": False,
        "account_id": args.account_id,
        "base_currency": snapshot.base_currency,
        "audit_chain_valid": ledger.verify_audit_chain(args.account_id),
        "snapshot": {
            "captured_at": snapshot.captured_at.isoformat(),
            "equity": str(snapshot.equity),
            "gross_exposure": str(snapshot.gross_exposure),
            "realized_pnl": str(snapshot.realized_pnl),
            "unrealized_pnl": str(snapshot.unrealized_pnl),
        },
        "cash_balances": cash_payload,
        "positions": positions_payload,
        "orders": orders_payload,
        "fill_count": len(fills),
        "notice": (
            "Local paper-account projection. Values are simulated ledger records, "
            "not live brokerage balances, executable quotes or investment advice."
        ),
    }

    output_path = Path(args.output).expanduser()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output_path.parent,
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(payload, temporary_file, indent=2, allow_nan=False)
            temporary_file.write("\\n")
        temporary_path.replace(output_path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()

    print(json.dumps({
        "paper_only": True,
        "account_id": args.account_id,
        "generated_at": generated_at.isoformat(),
        "output": output_path.as_posix(),
        "order_count": len(orders_payload),
        "position_count": len(positions_payload),
        "fill_count": len(fills),
        "audit_chain_valid": payload["audit_chain_valid"],
    }, indent=2, allow_nan=False))
    return 0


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
        if args.command == "paper":
            if args.paper_command == "account-create":
                return _run_paper_account_create(args)
            if args.paper_command == "propose":
                return _run_paper_propose(args)
            return _run_paper_dashboard_export(args)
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
