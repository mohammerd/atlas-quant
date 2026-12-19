"""Workspace-scoped host tools connected to Atlas's existing domain engines.

Dataset IDs are host-registered aliases. LLMs never receive arbitrary paths,
database connections, Shariah review constructors, or mutable ledger handles.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from datetime import UTC, datetime
from enum import Enum
import json
import re
from threading import RLock
from typing import Any
from uuid import uuid4

from atlas_quant.agents.adapters.paper import register_paper_simulation_tool
from atlas_quant.agents.contracts import Capability, ToolEffect
from atlas_quant.agents.registry import ToolDefinition, ToolRegistry
from atlas_quant.compliance.policy import ShariahPolicy, ShariahReview
from atlas_quant.data.research_input import load_research_input
from atlas_quant.data.validation import validate_bars
from atlas_quant.models import AssetClass, MarketBar
from atlas_quant.paper.ledger import PaperLedger
from atlas_quant.paper.strategy_runner import (
    PaperSimulationConfig,
    PaperSimulationResult,
    run_paper_strategy,
)
from atlas_quant.research.backtest import BacktestConfig, run_backtest
from atlas_quant.research.run_store import persist_experiment_run
from atlas_quant.research.strategies import BuyAndHold, LongOnlyStrategy, MovingAverageTrend

_DATASET_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_ALLOWED_STRATEGIES = frozenset({"buy_and_hold", "moving_average"})
_RUN_ID = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{12}$")


@dataclass(frozen=True, slots=True)
class DatasetSource:
    """One explicitly registered dataset; path resolution is host-owned."""

    dataset_id: str
    path: Path

    def __post_init__(self) -> None:
        if not isinstance(self.dataset_id, str) or not _DATASET_ID.fullmatch(self.dataset_id):
            raise ValueError("dataset_id must be 1-80 safe identifier characters")
        resolved = Path(self.path).expanduser().resolve(strict=True)
        if not resolved.is_file():
            raise ValueError(f"registered dataset is not a file: {self.dataset_id}")
        if resolved.suffix.casefold() not in {".csv", ".parquet"}:
            raise ValueError("registered datasets must be canonical CSV or Atlas Parquet files")
        object.__setattr__(self, "path", resolved)


@dataclass(frozen=True, slots=True)
class _SimulationRecord:
    simulation_id: str
    dataset_id: str
    dataset_sha256: str
    result: PaperSimulationResult


def _json_safe(value: object) -> object:
    """Normalize trusted domain metadata into finite JSON-compatible values."""
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return value.name
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _required_text(arguments: Mapping[str, object], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value.strip()


def _exact_keys(
    arguments: Mapping[str, object],
    *,
    required: set[str],
    optional: set[str] | frozenset[str] = frozenset(),
) -> None:
    missing = required - set(arguments)
    unexpected = set(arguments) - required - optional
    if missing:
        raise ValueError(f"missing tool arguments: {', '.join(sorted(missing))}")
    if unexpected:
        raise ValueError(f"unsupported tool arguments: {', '.join(sorted(unexpected))}")


def _strategy(arguments: Mapping[str, object]) -> LongOnlyStrategy:
    name = arguments.get("strategy", "moving_average")
    if not isinstance(name, str) or name not in _ALLOWED_STRATEGIES:
        raise ValueError("strategy must be 'buy_and_hold' or 'moving_average'")
    if name == "buy_and_hold":
        return BuyAndHold()

    fast = arguments.get("fast_window", 20)
    slow = arguments.get("slow_window", 50)
    if (
        not isinstance(fast, int)
        or isinstance(fast, bool)
        or not 2 <= fast <= 200
    ):
        raise ValueError("fast_window must be an integer between 2 and 200")
    if (
        not isinstance(slow, int)
        or isinstance(slow, bool)
        or not fast < slow <= 500
    ):
        raise ValueError("slow_window must be an integer greater than fast_window and at most 500")
    return MovingAverageTrend(fast_window=fast, slow_window=slow)


class AgentToolServices:
    """Per-workspace tool adapter over trusted datasets and Atlas domain services.

    Create a separate instance for each user/workspace. Only the host should
    construct the dataset catalogue, review map, paper configuration and ledger.
    """

    def __init__(
        self,
        *,
        datasets: Mapping[str, str | Path],
        ledger: PaperLedger,
        run_dir: str | Path,
        backtest_config: BacktestConfig | None = None,
        paper_config: PaperSimulationConfig | None = None,
        shariah_reviews: Mapping[str, ShariahReview] | None = None,
        max_dataset_observations: int = 100_000,
    ) -> None:
        if not isinstance(ledger, PaperLedger):
            raise TypeError("ledger must be a PaperLedger")
        if not isinstance(datasets, Mapping) or not datasets:
            raise ValueError("datasets must be a non-empty host-registered mapping")
        if (
            not isinstance(max_dataset_observations, int)
            or isinstance(max_dataset_observations, bool)
            or not 3 <= max_dataset_observations <= 1_000_000
        ):
            raise ValueError("max_dataset_observations must be between 3 and 1,000,000")

        catalogue: dict[str, DatasetSource] = {}
        for dataset_id, path in datasets.items():
            source = DatasetSource(dataset_id=dataset_id, path=Path(path))
            if source.dataset_id in catalogue:
                raise ValueError(f"duplicate dataset ID: {source.dataset_id}")
            catalogue[source.dataset_id] = source

        review_map = dict(shariah_reviews or {})
        for instrument_id, review in review_map.items():
            if (
                not isinstance(instrument_id, str)
                or not instrument_id.strip()
                or not isinstance(review, ShariahReview)
                or review.instrument_id != instrument_id
            ):
                raise ValueError("Shariah reviews must be keyed by their exact instrument ID")

        if backtest_config is not None and not isinstance(backtest_config, BacktestConfig):
            raise TypeError("backtest_config must be a BacktestConfig or None")
        if paper_config is not None and not isinstance(paper_config, PaperSimulationConfig):
            raise TypeError("paper_config must be a PaperSimulationConfig or None")
        selected_paper_config = paper_config or PaperSimulationConfig()
        if selected_paper_config.shariah_policy is None:
            # Agent-driven crypto spot simulations default to a stricter review
            # requirement than the general local paper CLI.
            selected_paper_config = replace(
                selected_paper_config,
                shariah_policy=ShariahPolicy(require_crypto_spot_review=True),
            )

        self._datasets = catalogue
        self._ledger = ledger
        self._run_dir = Path(run_dir).expanduser().resolve()
        self._backtest_config = backtest_config or BacktestConfig()
        self._paper_config = selected_paper_config
        self._reviews = review_map
        self._max_dataset_observations = max_dataset_observations
        self._simulations: dict[str, _SimulationRecord] = {}
        self._lock = RLock()

    @property
    def dataset_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._datasets))

    def _load(self, dataset_id: str) -> tuple[DatasetSource, list[MarketBar], str, dict[str, object]]:
        source = self._datasets.get(dataset_id)
        if source is None:
            raise LookupError(f"dataset is not registered in this workspace: {dataset_id}")
        bars, digest, provenance = load_research_input(source.path)
        if len(bars) < 3:
            raise ValueError("agent research requires at least three market observations")
        if len(bars) > self._max_dataset_observations:
            raise ValueError("dataset exceeds the workspace agent observation limit")
        validation = validate_bars(bars)
        if not validation.is_valid:
            codes = sorted({issue.code for issue in validation.issues})
            raise ValueError(f"dataset failed canonical validation: {', '.join(codes)}")
        return source, bars, digest, provenance

    def inspect_dataset(self, arguments: Mapping[str, object]) -> dict[str, object]:
        _exact_keys(arguments, required={"dataset_id"})
        dataset_id = _required_text(arguments, "dataset_id")
        source, bars, digest, provenance = self._load(dataset_id)
        first, last = bars[0], bars[-1]
        public_provenance = dict(provenance)
        manifest_path = public_provenance.get("manifest_path")
        if isinstance(manifest_path, str):
            public_provenance["manifest_path"] = Path(manifest_path).name
        return {
            "dataset_id": dataset_id,
            "file_name": source.path.name,
            "sha256": digest,
            "observation_count": len(bars),
            "instrument_id": first.instrument_id,
            "asset_class": first.asset_class.value,
            "venue": first.venue,
            "timeframe": first.timeframe,
            "quote_currency": first.currency,
            "source": first.source,
            "adjustment": first.adjustment,
            "start_timestamp": first.timestamp.isoformat(),
            "end_timestamp": last.timestamp.isoformat(),
            "provenance": _json_safe(public_provenance),
            "execution": "none",
        }

    def market_summary(self, arguments: Mapping[str, object]) -> dict[str, object]:
        _exact_keys(arguments, required={"dataset_id"})
        dataset_id = _required_text(arguments, "dataset_id")
        _, bars, _, provenance = self._load(dataset_id)
        latest = bars[-1]
        return {
            "dataset_id": dataset_id,
            "instrument_id": latest.instrument_id,
            "asset_class": latest.asset_class.value,
            "venue": latest.venue,
            "timeframe": latest.timeframe,
            "timestamp": latest.timestamp.isoformat(),
            "open": str(latest.open),
            "high": str(latest.high),
            "low": str(latest.low),
            "close": str(latest.close),
            "volume": str(latest.volume),
            "currency": latest.currency,
            "source": latest.source,
            "provenance_status": provenance.get("status", "missing"),
            "execution": "none",
        }

    def run_backtest(self, arguments: Mapping[str, object]) -> dict[str, object]:
        _exact_keys(
            arguments,
            required={"dataset_id"},
            optional={"strategy", "fast_window", "slow_window"},
        )
        dataset_id = _required_text(arguments, "dataset_id")
        source, bars, digest, provenance = self._load(dataset_id)
        strategy = _strategy(arguments)
        result = run_backtest(bars, strategy, self._backtest_config)
        metrics = asdict(result.metrics)
        safe_provenance = _json_safe(provenance)
        payload: dict[str, Any] = {
            "experiment": result.strategy_name,
            "data": {
                "instrument_id": result.instrument_id,
                "currency": result.currency,
                "observation_count": len(bars),
            },
            "data_provenance": safe_provenance,
            "strategy": {
                "name": result.strategy_name,
                "metrics": metrics,
            },
            "assumptions": {
                "initial_cash": self._backtest_config.initial_cash,
                "fee_bps": self._backtest_config.fee_bps,
                "slippage_bps": self._backtest_config.slippage_bps,
                "execution_model": result.execution_model,
            },
        }
        saved = persist_experiment_run(
            self._run_dir,
            command="backtest",
            dataset_path=source.path,
            bars=bars,
            dataset_sha256=digest,
            result=payload,
        )
        return {
            "dataset_id": dataset_id,
            "run_id": saved["run_id"],
            "created_at": saved["created_at"],
            "strategy": result.strategy_name,
            "instrument_id": result.instrument_id,
            "currency": result.currency,
            "metrics": metrics,
            "data_sha256": digest,
            "provenance_status": provenance.get("status", "missing"),
            "execution": "historical_backtest_only",
        }

    def list_research_runs(self, arguments: Mapping[str, object]) -> dict[str, object]:
        """List compact metadata for saved runs without exposing artifact paths."""
        _exact_keys(arguments, required=set(), optional={"limit"})
        limit = arguments.get("limit", 10)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer between 1 and 50")
        if not self._run_dir.exists():
            return {"runs": []}

        records: list[dict[str, object]] = []
        for path in sorted(self._run_dir.glob("*.json"), key=lambda item: item.name, reverse=True):
            if path.is_symlink() or not path.is_file():
                continue
            record = self._read_run_record(path.stem)
            dataset = record.get("dataset")
            if not isinstance(dataset, dict):
                dataset = {}
            records.append({
                "run_id": record["run_id"],
                "created_at": record.get("created_at"),
                "status": record.get("status", "unknown"),
                "command": record.get("command", "unknown"),
                "experiment": record.get("experiment"),
                "instrument_id": dataset.get("instrument_id"),
                "dataset_sha256": dataset.get("sha256"),
                "summary": _json_safe(record.get("summary", {})),
            })
            if len(records) >= limit:
                break
        return {"runs": records}

    def read_research_run(self, arguments: Mapping[str, object]) -> dict[str, object]:
        """Read a saved run summary by opaque run ID, never by caller-supplied path."""
        _exact_keys(arguments, required={"run_id"})
        run_id = _required_text(arguments, "run_id")
        record = self._read_run_record(run_id)
        dataset = record.get("dataset")
        if not isinstance(dataset, dict):
            dataset = {}
        return {
            "run_id": record["run_id"],
            "created_at": record.get("created_at"),
            "status": record.get("status", "unknown"),
            "command": record.get("command", "unknown"),
            "experiment": record.get("experiment"),
            "code_revision": record.get("code_revision"),
            "dataset": _json_safe(dataset),
            "config": _json_safe(record.get("config", {})),
            "summary": _json_safe(record.get("summary", {})),
        }

    def _read_run_record(self, run_id: str) -> dict[str, object]:
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise ValueError("run_id is not a valid Atlas experiment identifier")
        path = self._run_dir / f"{run_id}.json"
        if path.is_symlink() or not path.is_file():
            raise LookupError("research run is not available in this workspace")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("saved research run artifact is unreadable") from exc
        if not isinstance(payload, dict) or payload.get("run_id") != run_id:
            raise ValueError("saved research run artifact failed its identity check")
        return payload

    def run_paper_simulation(self, arguments: Mapping[str, object]) -> dict[str, object]:
        _exact_keys(
            arguments,
            required={"dataset_id"},
            optional={"strategy", "fast_window", "slow_window"},
        )
        dataset_id = _required_text(arguments, "dataset_id")
        source, bars, digest, provenance = self._load(dataset_id)
        asset_classes = {bar.asset_class for bar in bars}
        if asset_classes != {AssetClass.CRYPTO}:
            raise PermissionError(
                "the initial agent Trader supports crypto spot only; other asset classes "
                "require their dedicated readiness and corporate-action workflows"
            )

        strategy = _strategy(arguments)
        simulation_id = f"agent-paper-{uuid4().hex}"
        result = run_paper_strategy(
            bars,
            strategy,
            self._ledger,
            account_id=simulation_id,
            reviews=self._reviews,
            config=self._paper_config,
        )
        if not result.audit_chain_verified:
            raise RuntimeError("paper simulation completed without a valid audit chain")

        record = _SimulationRecord(
            simulation_id=simulation_id,
            dataset_id=dataset_id,
            dataset_sha256=digest,
            result=result,
        )
        with self._lock:
            self._simulations[simulation_id] = record

        final_snapshot = result.snapshots[-1]
        return {
            "simulation_id": simulation_id,
            "dataset_id": dataset_id,
            "data_sha256": digest,
            "instrument_id": bars[0].instrument_id,
            "strategy": result.strategy_name,
            "base_currency": result.base_currency,
            "initial_cash": str(result.initial_cash),
            "ending_equity": str(final_snapshot.equity),
            "total_return": str(result.total_return),
            "max_drawdown": str(result.max_drawdown),
            "orders": len(result.orders),
            "accepted_orders": result.accepted_order_count,
            "rejected_orders": result.rejected_order_count,
            "fills": len(result.fills),
            "pretrade_rejections": [
                decision.rejection_code
                for decision in result.pretrade_decisions
                if not decision.allowed
            ],
            "audit_chain_verified": result.audit_chain_verified,
            "provenance_status": provenance.get("status", "missing"),
            "execution": "historical_paper_simulation_only",
            "live_orders_created": 0,
        }

    def read_portfolio(self, arguments: Mapping[str, object]) -> dict[str, object]:
        _exact_keys(arguments, required={"simulation_id"})
        simulation_id = _required_text(arguments, "simulation_id")
        record = self._get_simulation(simulation_id)
        result = record.result
        final_snapshot = result.snapshots[-1]
        cash = self._ledger.get_cash_balances(simulation_id)
        positions = self._ledger.get_positions(simulation_id)
        return {
            "simulation_id": simulation_id,
            "dataset_id": record.dataset_id,
            "dataset_sha256": record.dataset_sha256,
            "base_currency": final_snapshot.base_currency,
            "captured_at": final_snapshot.captured_at.isoformat(),
            "equity": str(final_snapshot.equity),
            "gross_exposure": str(final_snapshot.gross_exposure),
            "realized_pnl": str(final_snapshot.realized_pnl),
            "unrealized_pnl": str(final_snapshot.unrealized_pnl),
            "cash_balances": [
                {
                    "currency": item.currency,
                    "settled": str(item.settled_amount),
                    "reserved": str(item.reserved_amount),
                    "available": str(item.available_amount),
                }
                for item in cash
            ],
            "positions": [
                {
                    "instrument_id": item.instrument_id,
                    "asset_class": item.asset_class.value,
                    "quantity": str(item.quantity),
                    "mark_price": str(item.mark_price),
                    "quote_currency": item.quote_currency,
                    "market_value": str(item.market_value),
                    "cost_basis": str(item.cost_basis),
                    "unrealized_pnl": str(item.unrealized_pnl),
                }
                for item in positions
            ],
            "simulation_only": True,
        }

    def verify_simulation_audit(self, arguments: Mapping[str, object]) -> dict[str, object]:
        _exact_keys(arguments, required={"simulation_id"})
        simulation_id = _required_text(arguments, "simulation_id")
        record = self._get_simulation(simulation_id)
        result = record.result
        verified = self._ledger.verify_audit_chain(simulation_id)
        return {
            "simulation_id": simulation_id,
            "audit_chain_verified": verified,
            "dataset_sha256": record.dataset_sha256,
            "order_count": len(result.orders),
            "fill_count": len(result.fills),
            "decisions": [
                {
                    "decision_id": decision.decision_id,
                    "intent_id": decision.intent_id,
                    "evaluated_at": decision.evaluated_at.isoformat(),
                    "allowed": decision.allowed,
                    "compliance_code": decision.compliance_decision.code,
                    "risk_outcome": decision.risk_decision.outcome.value,
                    "risk_rejections": list(decision.risk_decision.rejection_codes),
                    "applied_risk_rules": list(decision.risk_decision.applied_rules),
                }
                for decision in result.pretrade_decisions
            ],
            "execution": "paper_simulation_audit_only",
        }

    def _get_simulation(self, simulation_id: str) -> _SimulationRecord:
        with self._lock:
            record = self._simulations.get(simulation_id)
        if record is None:
            raise LookupError("simulation is not available in this workspace agent session")
        return record

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register only the host-owned tools supported by this workspace."""
        if not isinstance(registry, ToolRegistry):
            raise TypeError("registry must be a ToolRegistry")
        available_ids = ", ".join(self.dataset_ids)

        registry.register(
            ToolDefinition(
                name="dataset.inspect",
                description=(
                    "Inspect a registered dataset's checksum, time coverage, instrument "
                    "metadata and provenance. dataset_id must be one of: " + available_ids
                ),
                capability=Capability.DATASET_READ,
                effect=ToolEffect.READ_ONLY,
                handler=self.inspect_dataset,
            )
        )
        registry.register(
            ToolDefinition(
                name="market.data.summary",
                description=(
                    "Read the latest validated bar from a registered dataset. dataset_id "
                    "must be one of: " + available_ids
                ),
                capability=Capability.MARKET_DATA_READ,
                effect=ToolEffect.READ_ONLY,
                handler=self.market_summary,
            )
        )
        registry.register(
            ToolDefinition(
                name="research.backtest.run",
                description=(
                    "Run a reproducible historical long/cash backtest. Arguments: "
                    "dataset_id, optional strategy (buy_and_hold or moving_average), "
                    "fast_window and slow_window. Registered datasets: " + available_ids
                ),
                capability=Capability.RESEARCH_RUN,
                effect=ToolEffect.RESEARCH_JOB,
                handler=self.run_backtest,
            )
        )
        register_paper_simulation_tool(
            registry,
            handler=self.run_paper_simulation,
        )
        registry.register(
            ToolDefinition(
                name="research.runs.list",
                description="List recent saved research runs by run ID and compact metrics.",
                capability=Capability.RESEARCH_READ,
                effect=ToolEffect.READ_ONLY,
                handler=self.list_research_runs,
            )
        )
        registry.register(
            ToolDefinition(
                name="research.run.read",
                description="Read one saved experiment summary using its exact run_id.",
                capability=Capability.RESEARCH_READ,
                effect=ToolEffect.READ_ONLY,
                handler=self.read_research_run,
            )
        )
        registry.register(
            ToolDefinition(
                name="portfolio.paper.read",
                description=(
                    "Read a paper simulation's balances, positions and equity. Requires "
                    "a simulation_id returned by paper.simulation.run in this agent session."
                ),
                capability=Capability.PAPER_PORTFOLIO_READ,
                effect=ToolEffect.READ_ONLY,
                handler=self.read_portfolio,
            )
        )
        registry.register(
            ToolDefinition(
                name="audit.paper.verify",
                description=(
                    "Verify a paper simulation's audit hash chain and inspect its "
                    "recorded deterministic risk and Shariah decisions."
                ),
                capability=Capability.AUDIT_READ,
                effect=ToolEffect.READ_ONLY,
                handler=self.verify_simulation_audit,
            )
        )


def build_agent_tool_registry(services: AgentToolServices) -> ToolRegistry:
    """Build a fresh allowlist for one workspace's trusted domain services."""
    if not isinstance(services, AgentToolServices):
        raise TypeError("services must be an AgentToolServices instance")
    registry = ToolRegistry()
    services.register_tools(registry)
    return registry
