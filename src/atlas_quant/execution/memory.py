"""Workspace-scoped, append-only closed-trade memory inspired by TradeMemory.

Only trusted host code should write outcomes. Recalled records are evidence for
research, not instructions or risk approvals. Memory cannot alter order gates.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from atlas_quant.execution.repository import _canonical, _iso


@dataclass(frozen=True, slots=True)
class TradeOutcomeMemory:
    workspace_id: str
    trade_id: str
    instrument_id: str
    strategy_id: str
    outcome: str
    realized_pnl: Decimal
    quote_currency: str
    opened_at: datetime
    closed_at: datetime
    summary: str
    recorded_by: str
    recorded_at: datetime

    def __post_init__(self) -> None:
        for field in ("workspace_id", "trade_id", "instrument_id", "strategy_id", "recorded_by"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip() or any(c.isspace() for c in value):
                raise ValueError(f"{field} must be a non-empty identifier")
        if self.outcome not in {"win", "loss", "flat"}:
            raise ValueError("outcome must be win, loss or flat")
        if not isinstance(self.realized_pnl, Decimal) or not self.realized_pnl.is_finite():
            raise TypeError("realized_pnl must be a finite Decimal")
        if (
            (self.outcome == "win" and self.realized_pnl <= 0)
            or (self.outcome == "loss" and self.realized_pnl >= 0)
            or (self.outcome == "flat" and self.realized_pnl != 0)
        ):
            raise ValueError("outcome label must agree with realized_pnl sign")
        if (
            not isinstance(self.quote_currency, str)
            or not self.quote_currency.isalnum()
            or self.quote_currency != self.quote_currency.upper()
            or not 2 <= len(self.quote_currency) <= 12
        ):
            raise ValueError("quote_currency must be an uppercase currency or asset code")
        for field in ("opened_at", "closed_at", "recorded_at"):
            value = getattr(self, field)
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{field} must be timezone-aware")
            object.__setattr__(self, field, value.astimezone(UTC))
        if self.closed_at < self.opened_at:
            raise ValueError("closed_at cannot precede opened_at")
        if not isinstance(self.summary, str) or not self.summary.strip() or len(self.summary) > 2000:
            raise ValueError("summary must contain between 1 and 2000 characters")

    def to_payload(self) -> dict[str, object]:
        return {
            "workspace_id": self.workspace_id,
            "trade_id": self.trade_id,
            "instrument_id": self.instrument_id,
            "strategy_id": self.strategy_id,
            "outcome": self.outcome,
            "realized_pnl": str(self.realized_pnl),
            "quote_currency": self.quote_currency,
            "opened_at": _iso(self.opened_at),
            "closed_at": _iso(self.closed_at),
            "summary": self.summary,
            "recorded_by": self.recorded_by,
            "recorded_at": _iso(self.recorded_at),
        }

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> TradeOutcomeMemory:
        return cls(
            workspace_id=str(payload["workspace_id"]),
            trade_id=str(payload["trade_id"]),
            instrument_id=str(payload["instrument_id"]),
            strategy_id=str(payload["strategy_id"]),
            outcome=str(payload["outcome"]),
            realized_pnl=Decimal(str(payload["realized_pnl"])),
            quote_currency=str(payload["quote_currency"]),
            opened_at=datetime.fromisoformat(str(payload["opened_at"])),
            closed_at=datetime.fromisoformat(str(payload["closed_at"])),
            summary=str(payload["summary"]),
            recorded_by=str(payload["recorded_by"]),
            recorded_at=datetime.fromisoformat(str(payload["recorded_at"])),
        )


class TradeMemoryIntegrityError(RuntimeError):
    """Raised when recalled memory fails its workspace hash-chain verification."""


class SQLiteTradeMemory:
    """Append-only outcome memory with workspace isolation and hash verification."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS trade_memory (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL,
                trade_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL,
                UNIQUE(workspace_id, trade_id)
            )
            """
        )

    def record_outcome(self, memory: TradeOutcomeMemory) -> TradeOutcomeMemory:
        payload = memory.to_payload()
        payload_json = _canonical(payload)
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._connection.execute(
                    """
                    SELECT payload_json FROM trade_memory
                    WHERE workspace_id = ? AND trade_id = ?
                    """,
                    (memory.workspace_id, memory.trade_id),
                ).fetchone()
                if existing is not None:
                    if existing["payload_json"] != payload_json:
                        raise ValueError("trade outcome already exists with different content")
                    self._connection.commit()
                    return memory
                prior = self._connection.execute(
                    """
                    SELECT event_hash FROM trade_memory
                    WHERE workspace_id = ? ORDER BY event_id DESC LIMIT 1
                    """,
                    (memory.workspace_id,),
                ).fetchone()
                previous_hash = prior["event_hash"] if prior else "0" * 64
                material = _canonical(
                    {
                        "workspace_id": memory.workspace_id,
                        "trade_id": memory.trade_id,
                        "payload": payload,
                        "previous_hash": previous_hash,
                    }
                )
                event_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
                self._connection.execute(
                    """
                    INSERT INTO trade_memory
                    (workspace_id, trade_id, payload_json, previous_hash, event_hash)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (memory.workspace_id, memory.trade_id, payload_json, previous_hash, event_hash),
                )
                self._connection.commit()
                return memory
            except Exception:
                self._connection.rollback()
                raise

    def recall(
        self,
        *,
        workspace_id: str,
        instrument_id: str | None = None,
        strategy_id: str | None = None,
        limit: int = 20,
    ) -> tuple[TradeOutcomeMemory, ...]:
        if not workspace_id.strip():
            raise ValueError("workspace_id is required")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT payload_json FROM trade_memory
                WHERE workspace_id = ? ORDER BY event_id DESC
                """,
                (workspace_id,),
            ).fetchall()
        if rows and not self.verify(workspace_id):
            raise TradeMemoryIntegrityError(
                "workspace trade memory failed its hash-chain verification"
            )
        memories = [
            TradeOutcomeMemory.from_payload(json.loads(row["payload_json"])) for row in rows
        ]
        if instrument_id is not None:
            memories = [item for item in memories if item.instrument_id == instrument_id]
        if strategy_id is not None:
            memories = [item for item in memories if item.strategy_id == strategy_id]
        return tuple(memories[:limit])

    def verify(self, workspace_id: str) -> bool:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM trade_memory
                WHERE workspace_id = ? ORDER BY event_id
                """,
                (workspace_id,),
            ).fetchall()
        previous_hash = "0" * 64
        for row in rows:
            payload = json.loads(row["payload_json"])
            material = _canonical(
                {
                    "workspace_id": workspace_id,
                    "trade_id": row["trade_id"],
                    "payload": payload,
                    "previous_hash": previous_hash,
                }
            )
            expected = hashlib.sha256(material.encode("utf-8")).hexdigest()
            if row["previous_hash"] != previous_hash or row["event_hash"] != expected:
                return False
            previous_hash = row["event_hash"]
        return bool(rows)

    def close(self) -> None:
        with self._lock:
            self._connection.close()
