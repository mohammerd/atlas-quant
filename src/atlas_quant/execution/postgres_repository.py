"""PostgreSQL implementation of the workspace live-execution repository."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from atlas_quant.api.models import (
    StoredExecutionEvent,
    StoredExecutionFill,
    StoredExecutionHalt,
    StoredExecutionHaltEvent,
    StoredExecutionOrder,
    Workspace,
)
from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
    BrokerOrderReceipt,
    ExecutionRecord,
    ExecutionState,
)
from atlas_quant.execution.repository import (
    ExecutionHalted,
    ExecutionIntegrityError,
    ExecutionStateError,
    _canonical,
    _iso,
)


def _as_utc(value: datetime) -> datetime:
    """Treat timezone-naive SQLite-returned timestamps as UTC for test parity.

    Production PostgreSQL columns are timezone-aware. SQLite drops tzinfo even
    when DateTime(timezone=True) is declared, so persisted UTC values must be
    restored to UTC when read back through the local test adapter.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class PostgreSQLExecutionRepository:
    """Workspace-locked PostgreSQL execution store with append-only hash chains."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    @staticmethod
    def _record(row: StoredExecutionOrder) -> ExecutionRecord:
        return ExecutionRecord(
            order_id=row.order_id,
            workspace_id=str(row.workspace_id),
            intent_id=row.intent_id,
            client_order_id=row.client_order_id,
            fingerprint=row.fingerprint,
            state=ExecutionState(row.state),
            request_json=row.request_json,
            pretrade_json=row.pretrade_json,
            created_at=_as_utc(row.created_at),
            updated_at=_as_utc(row.updated_at),
            approval_actor_id=row.approval_actor_id,
            approved_at=_as_utc(row.approved_at) if row.approved_at is not None else None,
            approval_expires_at=(
                _as_utc(row.approval_expires_at)
                if row.approval_expires_at is not None else None
            ),
            venue_order_id=row.venue_order_id,
            receipt_json=row.receipt_json,
            account_connection_id=row.account_connection_id,
            account_credential_fingerprint=row.account_credential_fingerprint,
        )

    @staticmethod
    def _workspace_lock(db: Session, workspace_id: str) -> UUID:
        try:
            parsed = UUID(workspace_id)
        except (TypeError, ValueError):
            raise ValueError("workspace_id must be a UUID") from None
        row = db.scalar(select(Workspace).where(Workspace.id == parsed).with_for_update())
        if row is None:
            raise KeyError("workspace not found")
        return parsed

    @staticmethod
    def _append_order_event(
        db: Session,
        *,
        order_id: str,
        workspace_id: UUID,
        event_type: str,
        occurred_at: datetime,
        payload: dict[str, object],
    ) -> StoredExecutionEvent:
        previous = db.scalar(
            select(StoredExecutionEvent)
            .where(
                StoredExecutionEvent.order_id == order_id,
                StoredExecutionEvent.workspace_id == workspace_id,
            )
            .order_by(StoredExecutionEvent.sequence_number.desc())
            .limit(1)
            .with_for_update()
        )
        previous_hash = previous.event_hash if previous is not None else "0" * 64
        sequence = previous.sequence_number + 1 if previous is not None else 1
        occurred = _iso(occurred_at)
        event_body = {
            "order_id": order_id,
            "workspace_id": str(workspace_id),
            "event_type": event_type,
            "occurred_at": occurred,
            "payload": payload,
            "previous_hash": previous_hash,
        }
        event_hash = hashlib.sha256(_canonical(event_body).encode("utf-8")).hexdigest()
        record = StoredExecutionEvent(
            order_id=order_id,
            workspace_id=workspace_id,
            sequence_number=sequence,
            event_type=event_type,
            occurred_at=occurred_at.astimezone(UTC),
            payload=payload,
            previous_hash=previous_hash,
            event_hash=event_hash,
        )
        db.add(record)
        db.flush()
        return record

    @staticmethod
    def _append_halt_event(
        db: Session,
        *,
        workspace_id: UUID,
        halted: bool,
        reason: str,
        actor_id: str,
        occurred_at: datetime,
    ) -> StoredExecutionHaltEvent:
        previous = db.scalar(
            select(StoredExecutionHaltEvent)
            .where(StoredExecutionHaltEvent.workspace_id == workspace_id)
            .order_by(StoredExecutionHaltEvent.sequence_number.desc())
            .limit(1)
            .with_for_update()
        )
        previous_hash = previous.event_hash if previous is not None else "0" * 64
        sequence = previous.sequence_number + 1 if previous is not None else 1
        occurred = _iso(occurred_at)
        event_body = {
            "workspace_id": str(workspace_id),
            "halted": halted,
            "reason": reason,
            "actor_id": actor_id,
            "occurred_at": occurred,
            "previous_hash": previous_hash,
        }
        event_hash = hashlib.sha256(_canonical(event_body).encode("utf-8")).hexdigest()
        record = StoredExecutionHaltEvent(
            workspace_id=workspace_id,
            sequence_number=sequence,
            halted=halted,
            reason=reason,
            actor_id=actor_id,
            occurred_at=occurred_at.astimezone(UTC),
            previous_hash=previous_hash,
            event_hash=event_hash,
        )
        db.add(record)
        db.flush()
        return record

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
        with self._session_factory() as db, db.begin():
            parsed_workspace = self._workspace_lock(db, workspace_id)
            existing = db.scalar(
                select(StoredExecutionOrder)
                .where(
                    StoredExecutionOrder.workspace_id == parsed_workspace,
                    StoredExecutionOrder.intent_id == intent_id,
                )
                .with_for_update()
            )
            if existing is not None:
                if existing.fingerprint != fingerprint:
                    raise ExecutionIntegrityError(
                        "intent_id already exists in this workspace with a different payload"
                    )
                if (
                    existing.account_connection_id != account_connection_id
                    or existing.account_credential_fingerprint != account_credential_fingerprint
                ):
                    raise ExecutionIntegrityError(
                        "intent_id already exists with a different exchange account binding"
                    )
                return self._record(existing)
            record = StoredExecutionOrder(
                order_id=order_id,
                workspace_id=parsed_workspace,
                intent_id=intent_id,
                client_order_id=client_order_id,
                fingerprint=fingerprint,
                request_json=request_json,
                pretrade_json=pretrade_json,
                state=state.value,
                account_connection_id=account_connection_id,
                account_credential_fingerprint=account_credential_fingerprint,
                created_at=now.astimezone(UTC),
                updated_at=now.astimezone(UTC),
            )
            db.add(record)
            db.flush()
            self._append_order_event(
                db,
                order_id=order_id,
                workspace_id=parsed_workspace,
                event_type="proposal_created",
                occurred_at=now,
                payload={
                    "state": state.value,
                    "fingerprint": fingerprint,
                    "allowed": allowed,
                    "account_connection_id": account_connection_id,
                    "account_credential_fingerprint": account_credential_fingerprint,
                },
            )
            return self._record(record)

    def get(self, order_id: str, *, workspace_id: str) -> ExecutionRecord:
        with self._session_factory() as db:
            try:
                parsed_workspace = UUID(workspace_id)
            except (TypeError, ValueError):
                raise ValueError("workspace_id must be a UUID") from None
            row = db.scalar(select(StoredExecutionOrder).where(
                StoredExecutionOrder.order_id == order_id,
                StoredExecutionOrder.workspace_id == parsed_workspace,
            ))
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            return self._record(row)

    def list_orders(self, *, workspace_id: str, limit: int = 100) -> list[ExecutionRecord]:
        if isinstance(limit, bool) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._session_factory() as db:
            parsed_workspace = UUID(workspace_id)
            rows = db.scalars(
                select(StoredExecutionOrder)
                .where(StoredExecutionOrder.workspace_id == parsed_workspace)
                .order_by(StoredExecutionOrder.created_at.desc(), StoredExecutionOrder.order_id.desc())
                .limit(limit)
            ).all()
            return [self._record(row) for row in rows]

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
        with self._session_factory() as db, db.begin():
            parsed_workspace = self._workspace_lock(db, workspace_id)
            row = db.scalar(select(StoredExecutionOrder).where(
                StoredExecutionOrder.order_id == order_id,
                StoredExecutionOrder.workspace_id == parsed_workspace,
            ).with_for_update())
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            if row.state != ExecutionState.AWAITING_APPROVAL.value:
                raise ExecutionStateError("order is not awaiting approval")
            if row.fingerprint != fingerprint:
                raise ExecutionIntegrityError("approval fingerprint does not match the proposal")
            if (
                row.account_connection_id is not None
                and (
                    row.account_connection_id != account_connection_id
                    or row.account_credential_fingerprint != account_credential_fingerprint
                )
            ):
                raise ExecutionIntegrityError("execution order is already bound to different account credentials")
            if actor_type == "mandate" and (
                account_connection_id is None or account_credential_fingerprint is None
            ):
                raise ExecutionStateError("mandate-authorized orders require a credential-bound exchange account")
            row.account_connection_id = account_connection_id or row.account_connection_id
            row.account_credential_fingerprint = (
                account_credential_fingerprint or row.account_credential_fingerprint
            )
            row.state = ExecutionState.APPROVED.value
            row.approval_actor_id = actor_id
            row.approved_at = approved_at.astimezone(UTC)
            row.approval_expires_at = expires_at.astimezone(UTC)
            row.updated_at = approved_at.astimezone(UTC)
            self._append_order_event(
                db,
                order_id=order_id,
                workspace_id=parsed_workspace,
                event_type="human_approved" if actor_type == "human" else "mandate_authorized",
                occurred_at=approved_at,
                payload={
                    "actor_id": actor_id,
                    "fingerprint": fingerprint,
                    "expires_at": _iso(expires_at),
                    "authority": actor_type,
                    "account_connection_id": row.account_connection_id,
                    "account_credential_fingerprint": row.account_credential_fingerprint,
                },
            )
            db.flush()
            return self._record(row)

    def is_halted(self, workspace_id: str) -> bool:
        parsed_workspace = UUID(workspace_id)
        with self._session_factory() as db:
            row = db.get(StoredExecutionHalt, parsed_workspace)
            return bool(row.halted) if row is not None else False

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
        with self._session_factory() as db, db.begin():
            parsed_workspace = self._workspace_lock(db, workspace_id)
            self._append_halt_event(
                db,
                workspace_id=parsed_workspace,
                halted=halted,
                reason=reason.strip(),
                actor_id=actor_id,
                occurred_at=now,
            )
            record = db.get(StoredExecutionHalt, parsed_workspace)
            if record is None:
                record = StoredExecutionHalt(
                    workspace_id=parsed_workspace,
                    halted=halted,
                    reason=reason.strip(),
                    actor_id=actor_id,
                    updated_at=now.astimezone(UTC),
                )
                db.add(record)
            else:
                record.halted = halted
                record.reason = reason.strip()
                record.actor_id = actor_id
                record.updated_at = now.astimezone(UTC)
            db.flush()

    def verify_halt_history(self, workspace_id: str) -> bool:
        parsed_workspace = UUID(workspace_id)
        with self._session_factory() as db:
            rows = db.scalars(
                select(StoredExecutionHaltEvent)
                .where(StoredExecutionHaltEvent.workspace_id == parsed_workspace)
                .order_by(StoredExecutionHaltEvent.sequence_number.asc())
            ).all()
            if not rows:
                return False
            previous_hash = "0" * 64
            for row in rows:
                occurred = _iso(_as_utc(row.occurred_at))
                event_body = {
                    "workspace_id": str(parsed_workspace),
                    "halted": row.halted,
                    "reason": row.reason,
                    "actor_id": row.actor_id,
                    "occurred_at": occurred,
                    "previous_hash": previous_hash,
                }
                expected = hashlib.sha256(_canonical(event_body).encode("utf-8")).hexdigest()
                if row.previous_hash != previous_hash or row.event_hash != expected:
                    return False
                previous_hash = row.event_hash
            return True

    def begin_submit(
        self, order_id: str, *, workspace_id: str, now: datetime
    ) -> ExecutionRecord:
        with self._session_factory() as db, db.begin():
            parsed_workspace = self._workspace_lock(db, workspace_id)
            halt = db.scalar(select(StoredExecutionHalt).where(
                StoredExecutionHalt.workspace_id == parsed_workspace
            ).with_for_update())
            if halt is not None and halt.halted:
                raise ExecutionHalted("live execution is halted for this workspace")
            row = db.scalar(select(StoredExecutionOrder).where(
                StoredExecutionOrder.order_id == order_id,
                StoredExecutionOrder.workspace_id == parsed_workspace,
            ).with_for_update())
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            if row.state != ExecutionState.APPROVED.value:
                raise ExecutionStateError("order must have a valid approval before submission")
            if (
                row.approval_expires_at is None
                or _as_utc(row.approval_expires_at) <= _as_utc(now)
            ):
                raise ExecutionStateError("approval has expired; a new proposal is required")
            row.state = ExecutionState.SUBMITTING.value
            row.updated_at = now.astimezone(UTC)
            self._append_order_event(
                db,
                order_id=order_id,
                workspace_id=parsed_workspace,
                event_type="submission_started",
                occurred_at=now,
                payload={"client_order_id": row.client_order_id},
            )
            db.flush()
            return self._record(row)

    def mark_unknown(
        self,
        order_id: str,
        *,
        workspace_id: str,
        now: datetime,
        reason_code: str,
    ) -> None:
        with self._session_factory() as db, db.begin():
            parsed_workspace = self._workspace_lock(db, workspace_id)
            row = db.scalar(select(StoredExecutionOrder).where(
                StoredExecutionOrder.order_id == order_id,
                StoredExecutionOrder.workspace_id == parsed_workspace,
            ).with_for_update())
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            if row.state != ExecutionState.SUBMITTING.value:
                raise ExecutionStateError("only an in-flight submission can become unknown")
            row.state = ExecutionState.UNKNOWN.value
            row.updated_at = now.astimezone(UTC)
            self._append_order_event(
                db,
                order_id=order_id,
                workspace_id=parsed_workspace,
                event_type="submission_unknown",
                occurred_at=now,
                payload={"reason_code": reason_code},
            )
            db.flush()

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
        with self._session_factory() as db, db.begin():
            parsed_workspace = self._workspace_lock(db, workspace_id)
            row = db.scalar(select(StoredExecutionOrder).where(
                StoredExecutionOrder.order_id == order_id,
                StoredExecutionOrder.workspace_id == parsed_workspace,
            ).with_for_update())
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            current_state = ExecutionState(row.state)
            if current_state not in {
                ExecutionState.SUBMITTING,
                ExecutionState.UNKNOWN,
                ExecutionState.SUBMITTED,
                ExecutionState.PARTIALLY_FILLED,
            }:
                raise ExecutionStateError("order cannot accept a broker receipt in its current state")
            if receipt.client_order_id != row.client_order_id:
                raise ExecutionIntegrityError("broker receipt client_order_id mismatch")
            request = json.loads(row.request_json)
            requested_quantity = Decimal(request["quantity"])
            if receipt.executed_quantity > requested_quantity:
                raise ExecutionIntegrityError("broker reported fills above requested quantity")
            previous_payload = json.loads(row.receipt_json) if row.receipt_json else None
            previous_qty = Decimal(previous_payload["executed_quantity"]) if previous_payload else Decimal("0")
            previous_at = (
                datetime.fromisoformat(previous_payload["updated_at"])
                if previous_payload is not None else None
            )
            previous_venue_id = previous_payload.get("venue_order_id") if previous_payload else None
            if (
                previous_venue_id is not None
                and receipt.venue_order_id is not None
                and previous_venue_id != receipt.venue_order_id
            ):
                raise ExecutionIntegrityError("venue order ID changed during reconciliation")
            if previous_at is not None and receipt.updated_at < previous_at:
                raise ExecutionIntegrityError("broker receipt timestamp cannot move backwards")
            if receipt.executed_quantity < previous_qty:
                raise ExecutionIntegrityError("broker executed quantity cannot move backwards")
            if receipt.status.value == "open" and receipt.executed_quantity != 0:
                raise ExecutionIntegrityError("an open order receipt cannot contain executed quantity")
            if receipt.status.value == "partially_filled" and not (
                Decimal("0") < receipt.executed_quantity < requested_quantity
            ):
                raise ExecutionIntegrityError("partially-filled receipt quantity is inconsistent")
            if receipt.status.value == "filled" and receipt.executed_quantity != requested_quantity:
                raise ExecutionIntegrityError("filled receipt must equal the requested quantity")
            if receipt.status.value == "rejected" and receipt.executed_quantity != 0:
                raise ExecutionIntegrityError("rejected receipt cannot contain executed quantity")
            if current_state is ExecutionState.PARTIALLY_FILLED and state in {
                ExecutionState.SUBMITTED,
                ExecutionState.REJECTED,
            }:
                raise ExecutionStateError("a partially filled order cannot revert to open or rejected")
            local_updated_at = max(_as_utc(receipt.updated_at), _as_utc(row.updated_at))
            payload = receipt.to_payload()
            row.state = state.value
            row.updated_at = local_updated_at
            row.venue_order_id = receipt.venue_order_id
            row.receipt_json = _canonical(payload)
            self._append_order_event(
                db,
                order_id=order_id,
                workspace_id=parsed_workspace,
                event_type="broker_receipt_recorded",
                occurred_at=receipt.updated_at,
                payload={"state": state.value, "receipt": payload},
            )
            db.flush()
            return self._record(row)

    def record_fills(
        self,
        order_id: str,
        fills: tuple[BrokerFill, ...],
        *,
        workspace_id: str,
    ) -> int:
        """Persist provider fills idempotently and append one audit event per new fill."""
        if not isinstance(fills, tuple) or any(not isinstance(fill, BrokerFill) for fill in fills):
            raise TypeError("fills must be a tuple of BrokerFill values")
        inserted = 0
        with self._session_factory() as db, db.begin():
            parsed_workspace = self._workspace_lock(db, workspace_id)
            row = db.scalar(
                select(StoredExecutionOrder).where(
                    StoredExecutionOrder.order_id == order_id,
                    StoredExecutionOrder.workspace_id == parsed_workspace,
                ).with_for_update()
            )
            if row is None:
                raise KeyError(f"execution order not found in workspace: {order_id}")
            if row.venue_order_id is None:
                raise ExecutionStateError("order has no confirmed venue order ID for fill reconciliation")
            request = json.loads(row.request_json)
            requested_quantity = Decimal(request["quantity"])
            existing_rows = db.scalars(
                select(StoredExecutionFill).where(
                    StoredExecutionFill.order_id == order_id,
                    StoredExecutionFill.workspace_id == parsed_workspace,
                ).with_for_update()
            ).all()
            total_quantity = sum((Decimal(item.quantity) for item in existing_rows), Decimal("0"))
            for fill in fills:
                if (
                    fill.client_order_id != row.client_order_id
                    or fill.venue_order_id != row.venue_order_id
                    or fill.instrument_id != request["instrument_id"]
                    or fill.side.value != request["side"]
                ):
                    raise ExecutionIntegrityError("provider fill does not match the persisted order")
                payload = fill.to_payload()
                digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
                existing = db.scalar(
                    select(StoredExecutionFill).where(
                        StoredExecutionFill.order_id == order_id,
                        StoredExecutionFill.workspace_id == parsed_workspace,
                        StoredExecutionFill.provider == fill.provider,
                        StoredExecutionFill.provider_fill_id == fill.provider_fill_id,
                    ).with_for_update()
                )
                if existing is not None:
                    if existing.content_hash != digest:
                        raise ExecutionIntegrityError("provider fill ID was reused with different contents")
                    continue
                if total_quantity + fill.quantity > requested_quantity:
                    raise ExecutionIntegrityError("provider fills exceed the requested order quantity")
                db.add(StoredExecutionFill(
                    order_id=order_id,
                    workspace_id=parsed_workspace,
                    provider=fill.provider,
                    provider_fill_id=fill.provider_fill_id,
                    venue_order_id=fill.venue_order_id,
                    client_order_id=fill.client_order_id,
                    instrument_id=fill.instrument_id,
                    side=fill.side.value,
                    quantity=str(fill.quantity),
                    price=str(fill.price),
                    fees=[fee.to_payload() for fee in fill.fees],
                    executed_at=fill.executed_at,
                    payload=payload,
                    content_hash=digest,
                ))
                db.flush()
                self._append_order_event(
                    db,
                    order_id=order_id,
                    workspace_id=parsed_workspace,
                    event_type="provider_fill_recorded",
                    occurred_at=fill.executed_at,
                    payload={
                        "provider": fill.provider,
                        "provider_fill_id": fill.provider_fill_id,
                        "content_hash": digest,
                    },
                )
                total_quantity += fill.quantity
                inserted += 1
        return inserted

    def list_fills(self, order_id: str, *, workspace_id: str) -> list[BrokerFill]:
        try:
            parsed_workspace = UUID(workspace_id)
        except (TypeError, ValueError):
            raise ValueError("workspace_id must be a UUID") from None
        with self._session_factory() as db:
            rows = db.scalars(
                select(StoredExecutionFill)
                .where(
                    StoredExecutionFill.order_id == order_id,
                    StoredExecutionFill.workspace_id == parsed_workspace,
                )
                .order_by(
                    StoredExecutionFill.executed_at.asc(),
                    StoredExecutionFill.provider_fill_id.asc(),
                )
            ).all()
            return [
                BrokerFill(
                    provider=str(row.payload["provider"]),
                    provider_fill_id=str(row.payload["provider_fill_id"]),
                    venue_order_id=str(row.payload["venue_order_id"]),
                    client_order_id=str(row.payload["client_order_id"]),
                    instrument_id=str(row.payload["instrument_id"]),
                    side=Side(str(row.payload["side"])),
                    quantity=Decimal(str(row.payload["quantity"])),
                    price=Decimal(str(row.payload["price"])),
                    fees=tuple(
                        BrokerFee(
                            currency=str(fee["currency"]),
                            amount=Decimal(str(fee["amount"])),
                        )
                        for fee in row.payload.get("fees", [])
                    ),
                    executed_at=_as_utc(row.executed_at),
                )
                for row in rows
            ]

    def verify_audit_chain(self, order_id: str, *, workspace_id: str) -> bool:
        parsed_workspace = UUID(workspace_id)
        with self._session_factory() as db:
            rows = db.scalars(
                select(StoredExecutionEvent)
                .where(
                    StoredExecutionEvent.order_id == order_id,
                    StoredExecutionEvent.workspace_id == parsed_workspace,
                )
                .order_by(StoredExecutionEvent.sequence_number.asc())
            ).all()
            if not rows:
                return False
            previous_hash = "0" * 64
            for row in rows:
                event_body = {
                    "order_id": order_id,
                    "workspace_id": str(parsed_workspace),
                    "event_type": row.event_type,
                    "occurred_at": _iso(_as_utc(row.occurred_at)),
                    "payload": row.payload,
                    "previous_hash": previous_hash,
                }
                expected = hashlib.sha256(_canonical(event_body).encode("utf-8")).hexdigest()
                if row.previous_hash != previous_hash or row.event_hash != expected:
                    return False
                previous_hash = row.event_hash
            return True
