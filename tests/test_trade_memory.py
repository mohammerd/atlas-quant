from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.execution.memory import (
    SQLiteTradeMemory,
    TradeMemoryIntegrityError,
    TradeOutcomeMemory,
)


NOW = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def _memory(
    *,
    workspace_id: str = "workspace-a",
    trade_id: str = "trade-1",
    strategy_id: str = "momentum-v1",
    pnl: str = "12.50",
) -> TradeOutcomeMemory:
    return TradeOutcomeMemory(
        workspace_id=workspace_id,
        trade_id=trade_id,
        instrument_id="BTC/USDT",
        strategy_id=strategy_id,
        outcome="win" if Decimal(pnl) > 0 else "loss" if Decimal(pnl) < 0 else "flat",
        realized_pnl=Decimal(pnl),
        quote_currency="USDT",
        opened_at=NOW - timedelta(hours=2),
        closed_at=NOW - timedelta(hours=1),
        summary="Closed trade with verified ledger realization.",
        recorded_by="ledger-service",
        recorded_at=NOW,
    )


def test_memory_is_durable_scoped_and_idempotent(tmp_path) -> None:
    store = SQLiteTradeMemory(tmp_path / "memory.sqlite")
    first = _memory()
    store.record_outcome(first)
    store.record_outcome(first)
    store.record_outcome(_memory(workspace_id="workspace-b", trade_id="trade-1"))

    assert len(store.recall(workspace_id="workspace-a")) == 1
    assert len(store.recall(workspace_id="workspace-b")) == 1
    assert store.recall(workspace_id="workspace-a", instrument_id="ETH/USDT") == ()
    assert store.verify("workspace-a")
    assert store.verify("workspace-b")


def test_memory_rejects_mutation_and_invalid_outcome(tmp_path) -> None:
    store = SQLiteTradeMemory(tmp_path / "memory.sqlite")
    store.record_outcome(_memory())
    changed = TradeOutcomeMemory(
        workspace_id="workspace-a",
        trade_id="trade-1",
        instrument_id="BTC/USDT",
        strategy_id="momentum-v1",
        outcome="win",
        realized_pnl=Decimal("13"),
        quote_currency="USDT",
        opened_at=NOW - timedelta(hours=2),
        closed_at=NOW - timedelta(hours=1),
        summary="Changed historical summary.",
        recorded_by="ledger-service",
        recorded_at=NOW,
    )
    with pytest.raises(ValueError):
        store.record_outcome(changed)
    with pytest.raises(ValueError):
        TradeOutcomeMemory(
            workspace_id="workspace-a",
            trade_id="trade-2",
            instrument_id="BTC/USDT",
            strategy_id="momentum-v1",
            outcome="win",
            realized_pnl=Decimal("-1"),
            quote_currency="USDT",
            opened_at=NOW - timedelta(hours=2),
            closed_at=NOW - timedelta(hours=1),
            summary="Incorrect outcome label.",
            recorded_by="ledger-service",
            recorded_at=NOW,
        )


def test_hash_chain_detects_memory_payload_mutation(tmp_path) -> None:
    store = SQLiteTradeMemory(tmp_path / "memory.sqlite")
    store.record_outcome(_memory())
    assert store.verify("workspace-a")
    store._connection.execute(
        "UPDATE trade_memory SET payload_json = ? WHERE workspace_id = ?",
        ('{"tampered":true}', "workspace-a"),
    )
    assert not store.verify("workspace-a")
    with pytest.raises(TradeMemoryIntegrityError):
        store.recall(workspace_id="workspace-a")
