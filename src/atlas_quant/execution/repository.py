"""Workspace-scoped persistence for approval-gated live execution.

SQLite is the local V0.1 adapter. Hosted deployments must provide an equivalent
workspace-scoped PostgreSQL implementation and authenticated actor identity.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
    BrokerOrderReceipt,
    ExecutionRecord,
    ExecutionState,
)


class ExecutionRepositoryError(RuntimeError):
    """Base class for repository failures."""


class ExecutionIntegrityError(ExecutionRepositoryError):
    """Raised when immutable order identity or event history conflicts."""


class ExecutionStateError(ExecutionRepositoryError):
    """Raised when an order transition is not permitted."""


class ExecutionHalted(ExecutionRepositoryError):
    """Raised when the workspace live-execution kill switch is active."""


def _iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat()


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ExecutionRepository(Protocol):
    """Persistence port; every operation must enforce workspace ownership."""

    def create(self, **kwargs: object) -> ExecutionRecord: ...
    def get(self, order_id: str, *, workspace_id: str) -> ExecutionRecord: ...
    def record_fills(
        self, order_id: str, fills: tuple[BrokerFill, ...], *, workspace_id: str
    ) -> int: ...
    def list_fills(self, order_id: str, *, workspace_id: str) -> list[BrokerFill]: ...
    def approve(self, **kwargs: object) -> ExecutionRecord: ...
    def begin_submit(
        self, order_id: str, *, workspace_id: str, now: datetime
    ) -> ExecutionRecord: ...
    def mark_unknown(
        self, order_id: str, *, workspace_id: str, now: datetime, reason_code: str
    ) -> None: ...
    def record_receipt(
        self, order_id: str, receipt: BrokerOrderReceipt, *, workspace_id: str
    ) -> ExecutionRecord: ...
    def is_halted(self, workspace_id: str) -> bool: ...
    def set_halted(self, **kwargs: object) -> None: ...


class SQLiteExecutionRepository:
    """Thread-safe local store; no broker access is performed here."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS execution_orders (
                order_id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                intent_id TEXT NOT NULL,
                client_order_id TEXT NOT NULL UNIQUE,
                fingerprint TEXT NOT NULL,
                request_json TEXT NOT NULL,
                pretrade_json TEXT NOT NULL,
                state TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                approval_actor_id TEXT,
                approved_at TEXT,
                approval_expires_at TEXT,
                venue_order_id TEXT,
                receipt_json TEXT,
                account_connection_id TEXT,
                account_credential_fingerprint TEXT,
                UNIQUE(workspace_id, intent_id)
            )
            """
        )
        order_columns = {
            row["name"]
            for row in self._connection.execute("PRAGMA table_info(execution_orders)").fetchall()
        }
        if "account_connection_id" not in order_columns:
            self._connection.execute(
                "ALTER TABLE execution_orders ADD COLUMN account_connection_id TEXT"
            )
        if "account_credential_fingerprint" not in order_columns:
            self._connection.execute(
                "ALTER TABLE execution_orders ADD COLUMN account_credential_fingerprint TEXT"
            )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS execution_fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL REFERENCES execution_orders(order_id),
                workspace_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                provider_fill_id TEXT NOT NULL,
                venue_order_id TEXT NOT NULL,
                client_order_id TEXT NOT NULL,
                instrument_id TEXT NOT NULL,
                side TEXT NOT NULL,
                quantity TEXT NOT NULL,
                price TEXT NOT NULL,
                fees_json TEXT NOT NULL,
                executed_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                UNIQUE(order_id, provider, provider_fill_id)
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS ix_execution_fills_workspace_order_time
            ON execution_fills(workspace_id, order_id, executed_at)
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS execution_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL REFERENCES execution_orders(order_id),
                workspace_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL,
                UNIQUE(order_id, event_hash)
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS execution_halts (
                workspace_id TEXT PRIMARY KEY,
                halted INTEGER NOT NULL,
                reason TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS execution_halt_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL,
                halted INTEGER NOT NULL,
                reason TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL
            )
            """
        )

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
            except Exception:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

    def _append_event(
        self,
        connection: sqlite3.Connection,
        order_id: str,
        workspace_id: str,
        event_type: str,
        occurred_at: datetime,
        payload: dict[str, object],
    ) -> None:
        previous = connection.execute(
            """
            SELECT event_hash FROM execution_events
            WHERE order_id = ? AND workspace_id = ?
            ORDER BY event_id DESC LIMIT 1
            """,
            (order_id, workspace_id),
        ).fetchone()
        previous_hash = previous["event_hash"] if previous else "0" * 64
        payload_json = _canonical(payload)
        material = _canonical(
            {
                "order_id": order_id,
                "workspace_id": workspace_id,
                "event_type": event_type,
                "occurred_at": _iso(occurred_at),
                "payload": payload,
                "previous_hash": previous_hash,
            }
        )
        event_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
        connection.execute(
            """
            INSERT INTO execution_events
            (order_id, workspace_id, event_type, occurred_at, payload_json,
             previous_hash, event_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order_id, workspace_id, event_type, _iso(occurred_at),
                payload_json, previous_hash, event_hash,
            ),
        )

    @staticmethod
    def _record(row: sqlite3.Row) -> ExecutionRecord:
        return ExecutionRecord(
            order_id=row["order_id"],
            workspace_id=row["workspace_id"],
            intent_id=row["intent_id"],
            client_order_id=row["client_order_id"],
            fingerprint=row["fingerprint"],
            state=ExecutionState(row["state"]),
            request_json=row["request_json"],
            pretrade_json=row["pretrade_json"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            approval_actor_id=row["approval_actor_id"],
            approved_at=(
                datetime.fromisoformat(row["approved_at"]) if row["approved_at"] else None
            ),
            approval_expires_at=(
                datetime.fromisoformat(row["approval_expires_at"])
                if row["approval_expires_at"] else None
            ),
            venue_order_id=row["venue_order_id"],
            receipt_json=row["receipt_json"],
            account_connection_id=row["account_connection_id"],
            account_credential_fingerprint=row["account_credential_fingerprint"],
        )

    def get(self, order_id: str, *, workspace_id: str) -> ExecutionRecord:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT * FROM execution_orders
                WHERE order_id = ? AND workspace_id = ?
                """,
                (order_id, workspace_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            return self._record(row)

    def create(
        self,
        *,
        order_id: str,
        workspace_id: str,
        intent_id: str,
        client_order_id: str,
        fingerprint: str,
        request_json: str,
        pretrade_json: str,
        allowed: bool,
        now: datetime,
        account_connection_id: str | None = None,
        account_credential_fingerprint: str | None = None,
    ) -> ExecutionRecord:
        if not workspace_id.strip():
            raise ValueError("workspace_id is required")
        if account_connection_id is not None and (
            not account_connection_id.strip() or len(account_connection_id) > 128
        ):
            raise ValueError("account_connection_id must be a non-empty identifier")
        if account_credential_fingerprint is not None and (
            len(account_credential_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in account_credential_fingerprint)
        ):
            raise ValueError("account_credential_fingerprint must be lowercase SHA-256")
        if (account_connection_id is None) != (account_credential_fingerprint is None):
            raise ValueError("account connection and credential fingerprint must be supplied together")
        state = ExecutionState.AWAITING_APPROVAL if allowed else ExecutionState.BLOCKED
        with self._transaction() as connection:
            existing = connection.execute(
                """
                SELECT * FROM execution_orders
                WHERE workspace_id = ? AND intent_id = ?
                """,
                (workspace_id, intent_id),
            ).fetchone()
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    raise ExecutionIntegrityError(
                        "intent_id already exists in this workspace with a different payload"
                    )
                if (
                    existing["account_connection_id"] != account_connection_id
                    or existing["account_credential_fingerprint"] != account_credential_fingerprint
                ):
                    raise ExecutionIntegrityError(
                        "intent_id already exists with a different exchange account binding"
                    )
                return self._record(existing)
            connection.execute(
                """
                INSERT INTO execution_orders
                (order_id, workspace_id, intent_id, client_order_id, fingerprint,
                 request_json, pretrade_json, state, created_at, updated_at,
                 account_connection_id, account_credential_fingerprint)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id, workspace_id, intent_id, client_order_id, fingerprint,
                    request_json, pretrade_json, state.value, _iso(now), _iso(now),
                    account_connection_id, account_credential_fingerprint,
                ),
            )
            self._append_event(
                connection, order_id, workspace_id, "proposal_created", now,
                {
                    "state": state.value,
                    "fingerprint": fingerprint,
                    "allowed": allowed,
                    "account_connection_id": account_connection_id,
                    "account_credential_fingerprint": account_credential_fingerprint,
                },
            )
            row = connection.execute(
                "SELECT * FROM execution_orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            return self._record(row)

    def approve(
        self,
        *,
        order_id: str,
        workspace_id: str,
        fingerprint: str,
        actor_id: str,
        actor_type: str,
        approved_at: datetime,
        expires_at: datetime,
        account_connection_id: str | None = None,
        account_credential_fingerprint: str | None = None,
    ) -> ExecutionRecord:
        if actor_type not in {"human", "mandate"}:
            raise ExecutionStateError("approval must come from a human or a verified human-approved mandate")
        if not actor_id.strip():
            raise ValueError("actor_id must not be empty")
        if expires_at <= approved_at:
            raise ValueError("approval expiry must be after approval time")
        if account_connection_id is not None and (
            not account_connection_id.strip() or len(account_connection_id) > 128
        ):
            raise ValueError("account_connection_id must be a non-empty identifier")
        if account_credential_fingerprint is not None and (
            len(account_credential_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in account_credential_fingerprint)
        ):
            raise ValueError("account_credential_fingerprint must be a lowercase SHA-256 digest")
        if (account_connection_id is None) != (account_credential_fingerprint is None):
            raise ValueError("account connection and credential fingerprint must be supplied together")
        with self._transaction() as connection:
            row = connection.execute(
                """
                SELECT * FROM execution_orders
                WHERE order_id = ? AND workspace_id = ?
                """,
                (order_id, workspace_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            if row["state"] != ExecutionState.AWAITING_APPROVAL.value:
                raise ExecutionStateError("order is not awaiting human approval")
            if row["fingerprint"] != fingerprint:
                raise ExecutionIntegrityError("approval fingerprint does not match the proposal")
            if (
                row["account_connection_id"] is not None
                and (
                    row["account_connection_id"] != account_connection_id
                    or row["account_credential_fingerprint"] != account_credential_fingerprint
                )
            ):
                raise ExecutionIntegrityError("execution order is already bound to different account credentials")
            if actor_type == "mandate" and (
                account_connection_id is None or account_credential_fingerprint is None
            ):
                raise ExecutionStateError("mandate-authorized orders require a credential-bound exchange account")
            bound_account = account_connection_id or row["account_connection_id"]
            bound_fingerprint = account_credential_fingerprint or row["account_credential_fingerprint"]
            connection.execute(
                """
                UPDATE execution_orders
                SET state = ?, approval_actor_id = ?, approved_at = ?,
                    approval_expires_at = ?, updated_at = ?, account_connection_id = ?,
                    account_credential_fingerprint = ?
                WHERE order_id = ? AND workspace_id = ?
                """,
                (
                    ExecutionState.APPROVED.value, actor_id, _iso(approved_at),
                    _iso(expires_at), _iso(approved_at), bound_account, bound_fingerprint,
                    order_id, workspace_id,
                ),
            )
            self._append_event(
                connection, order_id, workspace_id,
                "human_approved" if actor_type == "human" else "mandate_authorized",
                approved_at,
                {
                    "actor_id": actor_id,
                    "fingerprint": fingerprint,
                    "expires_at": _iso(expires_at),
                    "authority": actor_type,
                    "account_connection_id": bound_account,
                    "account_credential_fingerprint": bound_fingerprint,
                },
            )
            updated = connection.execute(
                """
                SELECT * FROM execution_orders
                WHERE order_id = ? AND workspace_id = ?
                """,
                (order_id, workspace_id),
            ).fetchone()
            return self._record(updated)

    def is_halted(self, workspace_id: str) -> bool:
        if not workspace_id.strip():
            raise ValueError("workspace_id is required")
        with self._lock:
            row = self._connection.execute(
                "SELECT halted FROM execution_halts WHERE workspace_id = ?",
                (workspace_id,),
            ).fetchone()
        return bool(row["halted"]) if row else False

    def set_halted(
        self,
        workspace_id: str,
        *,
        halted: bool,
        reason: str,
        actor_id: str,
        now: datetime,
        actor_type: str = "human",
    ) -> None:
        if actor_type != "human":
            raise PermissionError("only a human operator can change the execution halt")
        if not workspace_id.strip() or not actor_id.strip() or not reason.strip():
            raise ValueError("workspace_id, actor_id and reason are required")
        if not isinstance(halted, bool):
            raise TypeError("halted must be a boolean")
        occurred_at = _iso(now)
        with self._transaction() as connection:
            previous = connection.execute(
                """
                SELECT event_hash FROM execution_halt_events
                WHERE workspace_id = ? ORDER BY event_id DESC LIMIT 1
                """,
                (workspace_id,),
            ).fetchone()
            previous_hash = previous["event_hash"] if previous else "0" * 64
            event = {
                "workspace_id": workspace_id,
                "halted": halted,
                "reason": reason,
                "actor_id": actor_id,
                "occurred_at": occurred_at,
                "previous_hash": previous_hash,
            }
            event_hash = hashlib.sha256(_canonical(event).encode("utf-8")).hexdigest()
            connection.execute(
                """
                INSERT INTO execution_halt_events
                (workspace_id, halted, reason, actor_id, occurred_at, previous_hash, event_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    workspace_id, int(halted), reason, actor_id,
                    occurred_at, previous_hash, event_hash,
                ),
            )
            connection.execute(
                """
                INSERT INTO execution_halts
                (workspace_id, halted, reason, actor_id, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(workspace_id) DO UPDATE SET
                    halted = excluded.halted,
                    reason = excluded.reason,
                    actor_id = excluded.actor_id,
                    updated_at = excluded.updated_at
                """,
                (workspace_id, int(halted), reason, actor_id, occurred_at),
            )

    def verify_halt_history(self, workspace_id: str) -> bool:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM execution_halt_events
                WHERE workspace_id = ? ORDER BY event_id
                """,
                (workspace_id,),
            ).fetchall()
        previous_hash = "0" * 64
        for row in rows:
            event = {
                "workspace_id": workspace_id,
                "halted": bool(row["halted"]),
                "reason": row["reason"],
                "actor_id": row["actor_id"],
                "occurred_at": row["occurred_at"],
                "previous_hash": previous_hash,
            }
            expected = hashlib.sha256(_canonical(event).encode("utf-8")).hexdigest()
            if row["previous_hash"] != previous_hash or row["event_hash"] != expected:
                return False
            previous_hash = row["event_hash"]
        return bool(rows)

    def begin_submit(
        self, order_id: str, *, workspace_id: str, now: datetime
    ) -> ExecutionRecord:
        with self._transaction() as connection:
            halt = connection.execute(
                "SELECT halted FROM execution_halts WHERE workspace_id = ?",
                (workspace_id,),
            ).fetchone()
            if halt is not None and bool(halt["halted"]):
                raise ExecutionHalted("live execution is halted for this workspace")
            row = connection.execute(
                """
                SELECT * FROM execution_orders
                WHERE order_id = ? AND workspace_id = ?
                """,
                (order_id, workspace_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            if row["state"] != ExecutionState.APPROVED.value:
                raise ExecutionStateError("order must have a valid human approval before submission")
            expiry = datetime.fromisoformat(row["approval_expires_at"])
            if expiry <= now:
                raise ExecutionStateError("human approval has expired; a new proposal is required")
            connection.execute(
                """
                UPDATE execution_orders SET state = ?, updated_at = ?
                WHERE order_id = ? AND workspace_id = ?
                """,
                (ExecutionState.SUBMITTING.value, _iso(now), order_id, workspace_id),
            )
            self._append_event(
                connection, order_id, workspace_id, "submission_started", now,
                {"client_order_id": row["client_order_id"]},
            )
            updated = connection.execute(
                """
                SELECT * FROM execution_orders
                WHERE order_id = ? AND workspace_id = ?
                """,
                (order_id, workspace_id),
            ).fetchone()
            return self._record(updated)

    def mark_unknown(
        self,
        order_id: str,
        *,
        workspace_id: str,
        now: datetime,
        reason_code: str,
    ) -> None:
        with self._transaction() as connection:
            row = connection.execute(
                """
                SELECT state FROM execution_orders
                WHERE order_id = ? AND workspace_id = ?
                """,
                (order_id, workspace_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            if row["state"] != ExecutionState.SUBMITTING.value:
                raise ExecutionStateError("only an in-flight submission can become unknown")
            connection.execute(
                """
                UPDATE execution_orders SET state = ?, updated_at = ?
                WHERE order_id = ? AND workspace_id = ?
                """,
                (ExecutionState.UNKNOWN.value, _iso(now), order_id, workspace_id),
            )
            self._append_event(
                connection, order_id, workspace_id, "submission_unknown", now,
                {"reason_code": reason_code},
            )

    def record_fills(
        self,
        order_id: str,
        fills: tuple[BrokerFill, ...],
        *,
        workspace_id: str,
    ) -> int:
        """Persist provider fills idempotently in the local ledger."""
        if not isinstance(fills, tuple) or any(not isinstance(fill, BrokerFill) for fill in fills):
            raise TypeError("fills must be a tuple of BrokerFill values")
        inserted = 0
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM execution_orders WHERE order_id = ? AND workspace_id = ?",
                (order_id, workspace_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            if row["venue_order_id"] is None:
                raise ExecutionStateError("order has no confirmed venue order ID for fill reconciliation")
            request = json.loads(row["request_json"])
            requested_quantity = Decimal(request["quantity"])
            existing_rows = connection.execute(
                "SELECT quantity FROM execution_fills WHERE order_id = ? AND workspace_id = ?",
                (order_id, workspace_id),
            ).fetchall()
            total_quantity = sum((Decimal(item["quantity"]) for item in existing_rows), Decimal("0"))
            for fill in fills:
                if (
                    fill.client_order_id != row["client_order_id"]
                    or fill.venue_order_id != row["venue_order_id"]
                    or fill.instrument_id != request["instrument_id"]
                    or fill.side.value != request["side"]
                ):
                    raise ExecutionIntegrityError("provider fill does not match the persisted order")
                payload = fill.to_payload()
                digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
                previous = connection.execute(
                    "SELECT content_hash FROM execution_fills WHERE order_id = ? AND workspace_id = ? "
                    "AND provider = ? AND provider_fill_id = ?",
                    (order_id, workspace_id, fill.provider, fill.provider_fill_id),
                ).fetchone()
                if previous is not None:
                    if previous["content_hash"] != digest:
                        raise ExecutionIntegrityError("provider fill ID was reused with different contents")
                    continue
                if total_quantity + fill.quantity > requested_quantity:
                    raise ExecutionIntegrityError("provider fills exceed the requested order quantity")
                connection.execute(
                    """
                    INSERT INTO execution_fills
                    (order_id, workspace_id, provider, provider_fill_id, venue_order_id,
                     client_order_id, instrument_id, side, quantity, price, fees_json,
                     executed_at, payload_json, content_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_id, workspace_id, fill.provider, fill.provider_fill_id,
                        fill.venue_order_id, fill.client_order_id, fill.instrument_id,
                        fill.side.value, str(fill.quantity), str(fill.price),
                        _canonical([fee.to_payload() for fee in fill.fees]),
                        _iso(fill.executed_at), _canonical(payload), digest,
                    ),
                )
                self._append_event(
                    connection, order_id, workspace_id, "provider_fill_recorded",
                    fill.executed_at,
                    {
                        "provider": fill.provider,
                        "provider_fill_id": fill.provider_fill_id,
                        "content_hash": digest,
                    },
                )
                total_quantity += fill.quantity
                inserted += 1
        return inserted

    def list_fills(self, order_id: str, *, workspace_id: str) -> list[BrokerFill]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT payload_json FROM execution_fills
                WHERE order_id = ? AND workspace_id = ?
                ORDER BY executed_at ASC, provider_fill_id ASC
                """,
                (order_id, workspace_id),
            ).fetchall()
        result = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            result.append(BrokerFill(
                provider=str(payload["provider"]),
                provider_fill_id=str(payload["provider_fill_id"]),
                venue_order_id=str(payload["venue_order_id"]),
                client_order_id=str(payload["client_order_id"]),
                instrument_id=str(payload["instrument_id"]),
                side=Side(str(payload["side"])),
                quantity=Decimal(str(payload["quantity"])),
                price=Decimal(str(payload["price"])),
                fees=tuple(
                    BrokerFee(
                        currency=str(fee["currency"]),
                        amount=Decimal(str(fee["amount"])),
                    )
                    for fee in payload.get("fees", [])
                ),
                executed_at=datetime.fromisoformat(str(payload["executed_at"])),
            ))
        return result

    def record_receipt(
        self,
        order_id: str,
        receipt: BrokerOrderReceipt,
        *,
        workspace_id: str,
    ) -> ExecutionRecord:
        state_map = {
            "open": ExecutionState.SUBMITTED,
            "partially_filled": ExecutionState.PARTIALLY_FILLED,
            "filled": ExecutionState.FILLED,
            "cancelled": ExecutionState.CANCELLED,
            "rejected": ExecutionState.REJECTED,
            "expired": ExecutionState.CANCELLED,
            "unknown": ExecutionState.UNKNOWN,
        }
        state = state_map[receipt.status.value]
        payload = receipt.to_payload()
        with self._transaction() as connection:
            row = connection.execute(
                """
                SELECT * FROM execution_orders
                WHERE order_id = ? AND workspace_id = ?
                """,
                (order_id, workspace_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            current_state = ExecutionState(row["state"])
            if current_state not in {
                ExecutionState.SUBMITTING,
                ExecutionState.UNKNOWN,
                ExecutionState.SUBMITTED,
                ExecutionState.PARTIALLY_FILLED,
            }:
                raise ExecutionStateError("order cannot accept a broker receipt in its current state")
            if receipt.client_order_id != row["client_order_id"]:
                raise ExecutionIntegrityError("broker receipt client_order_id mismatch")
            request = json.loads(row["request_json"])
            requested_quantity = Decimal(request["quantity"])
            if receipt.executed_quantity > requested_quantity:
                raise ExecutionIntegrityError("broker reported fills above requested quantity")

            prior_quantity = Decimal("0")
            previous_receipt_at: datetime | None = None
            if row["receipt_json"] is not None:
                previous_receipt = json.loads(row["receipt_json"])
                prior_quantity = Decimal(previous_receipt["executed_quantity"])
                previous_receipt_at = datetime.fromisoformat(previous_receipt["updated_at"])
                prior_venue_id = previous_receipt.get("venue_order_id")
                if (
                    prior_venue_id is not None
                    and receipt.venue_order_id is not None
                    and prior_venue_id != receipt.venue_order_id
                ):
                    raise ExecutionIntegrityError("venue order ID changed during reconciliation")
            # Compare venue event time only with the previous venue receipt. A timeout
            # may update Atlas's local state after the venue already accepted the order.
            if previous_receipt_at is not None and receipt.updated_at < previous_receipt_at:
                raise ExecutionIntegrityError("broker receipt timestamp cannot move backwards")
            local_updated_at = max(
                receipt.updated_at,
                datetime.fromisoformat(row["updated_at"]),
            )
            if receipt.executed_quantity < prior_quantity:
                raise ExecutionIntegrityError("broker executed quantity cannot move backwards")
            if receipt.status.value == "open" and receipt.executed_quantity != 0:
                raise ExecutionIntegrityError("an open order receipt cannot contain executed quantity")
            if receipt.status.value == "partially_filled" and not (
                0 < receipt.executed_quantity < requested_quantity
            ):
                raise ExecutionIntegrityError("partially-filled receipt quantity is inconsistent")
            if receipt.status.value == "filled" and receipt.executed_quantity != requested_quantity:
                raise ExecutionIntegrityError("filled receipt must equal the requested quantity")
            if receipt.status.value == "rejected" and receipt.executed_quantity != 0:
                raise ExecutionIntegrityError("rejected receipt cannot contain executed quantity")
            if (
                current_state is ExecutionState.PARTIALLY_FILLED
                and state in {ExecutionState.SUBMITTED, ExecutionState.REJECTED}
            ):
                raise ExecutionStateError("a partially filled order cannot revert to open or rejected")

            connection.execute(
                """
                UPDATE execution_orders
                SET state = ?, updated_at = ?, venue_order_id = ?, receipt_json = ?
                WHERE order_id = ? AND workspace_id = ?
                """,
                (
                    state.value, _iso(local_updated_at), receipt.venue_order_id,
                    _canonical(payload), order_id, workspace_id,
                ),
            )
            self._append_event(
                connection, order_id, workspace_id, "broker_receipt_recorded",
                receipt.updated_at, {"state": state.value, "receipt": payload},
            )
            updated = connection.execute(
                """
                SELECT * FROM execution_orders
                WHERE order_id = ? AND workspace_id = ?
                """,
                (order_id, workspace_id),
            ).fetchone()
            return self._record(updated)

    def verify_audit_chain(self, order_id: str, *, workspace_id: str) -> bool:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM execution_events
                WHERE order_id = ? AND workspace_id = ?
                ORDER BY event_id
                """,
                (order_id, workspace_id),
            ).fetchall()
        previous_hash = "0" * 64
        for row in rows:
            material = _canonical(
                {
                    "order_id": order_id,
                    "workspace_id": workspace_id,
                    "event_type": row["event_type"],
                    "occurred_at": row["occurred_at"],
                    "payload": json.loads(row["payload_json"]),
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
