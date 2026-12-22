"""Human-approved execution orchestration over host-injected broker adapters."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from atlas_quant.execution.adapters import BrokerAdapter
from atlas_quant.execution.contracts import (
    BrokerOrderReceipt,
    ExecutionRecord,
    ExecutionRequest,
    ExecutionState,
    execution_fingerprint,
)
from atlas_quant.execution.repository import (
    ExecutionHalted,
    ExecutionRepository,
    ExecutionStateError,
)
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint


class ExecutionApprovalError(RuntimeError):
    """Raised when a live order lacks a current, matching human approval."""


class ExecutionSubmissionUnknown(RuntimeError):
    """Submission outcome is uncertain; reconcile before taking another action."""


class ExecutionService:
    """Coordinate proposal, human approval, broker submission and reconciliation.

    The service never evaluates risk itself. It accepts only the existing Atlas
    deterministic PreTradeDecision and requires both independent gates to pass.
    Agents are not given this service or a broker adapter.
    """

    def __init__(
        self,
        repository: ExecutionRepository,
        *,
        approval_ttl_seconds: int = 300,
        max_pretrade_age_seconds: int = 60,
    ) -> None:
        if approval_ttl_seconds <= 0 or max_pretrade_age_seconds <= 0:
            raise ValueError("approval and pre-trade validity windows must be positive")
        self.repository = repository
        self.approval_ttl_seconds = approval_ttl_seconds
        self.max_pretrade_age_seconds = max_pretrade_age_seconds

    @staticmethod
    def _now(value: datetime | None) -> datetime:
        result = value or datetime.now(UTC)
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        return result.astimezone(UTC)

    def propose(
        self,
        request: ExecutionRequest,
        decision: PreTradeDecision,
        *,
        workspace_id: str,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Persist a workspace-scoped proposal; this method cannot contact a venue."""
        if not isinstance(request, ExecutionRequest):
            raise TypeError("request must be an ExecutionRequest")
        if not isinstance(decision, PreTradeDecision):
            raise TypeError("decision must be a PreTradeDecision")
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise ValueError("workspace_id must be provided by the trusted host")
        if request.intent.intent_id != decision.intent_id:
            raise ValueError("pre-trade decision does not match the order intent")
        if decision.intent_fingerprint != order_intent_fingerprint(request.intent):
            raise ValueError(
                "pre-trade gates did not evaluate this exact order intent; re-run both gates"
            )
        timestamp = self._now(now)
        fingerprint = execution_fingerprint(request, decision)
        request_json = json.dumps(
            request.to_payload(), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        pretrade_json = json.dumps(
            decision.to_payload(), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        order_id = str(uuid.uuid4())
        return self.repository.create(
            order_id=order_id,
            workspace_id=workspace_id,
            intent_id=request.intent.intent_id,
            client_order_id=f"atlas-{order_id}",
            fingerprint=fingerprint,
            request_json=request_json,
            pretrade_json=pretrade_json,
            allowed=decision.allowed,
            now=timestamp,
        )

    def approve(
        self,
        order_id: str,
        *,
        workspace_id: str,
        fingerprint: str,
        actor_id: str,
        actor_type: str = "human",
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Record a human approval bound to the exact payload and gate result."""
        approved_at = self._now(now)
        expires_at = approved_at + timedelta(seconds=self.approval_ttl_seconds)
        try:
            return self.repository.approve(
                order_id=order_id,
                workspace_id=workspace_id,
                fingerprint=fingerprint,
                actor_id=actor_id,
                actor_type=actor_type,
                approved_at=approved_at,
                expires_at=expires_at,
            )
        except ExecutionStateError as exc:
            raise ExecutionApprovalError(str(exc)) from exc

    def halt(
        self,
        workspace_id: str,
        *,
        actor_id: str,
        reason: str,
        actor_type: str = "human",
        now: datetime | None = None,
    ) -> None:
        self.repository.set_halted(
            workspace_id,
            halted=True,
            reason=reason,
            actor_id=actor_id,
            actor_type=actor_type,
            now=self._now(now),
        )

    def resume(
        self,
        workspace_id: str,
        *,
        actor_id: str,
        reason: str,
        actor_type: str = "human",
        now: datetime | None = None,
    ) -> None:
        self.repository.set_halted(
            workspace_id,
            halted=False,
            reason=reason,
            actor_id=actor_id,
            actor_type=actor_type,
            now=self._now(now),
        )

    def submit(
        self,
        order_id: str,
        request: ExecutionRequest,
        decision: PreTradeDecision,
        adapter: BrokerAdapter,
        *,
        workspace_id: str,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Submit once after approval; uncertain results are reconciled, not retried."""
        timestamp = self._now(now)
        if self.repository.is_halted(workspace_id):
            raise ExecutionHalted("live execution is halted for this workspace")
        record = self.repository.get(order_id, workspace_id=workspace_id)
        if record.state is not ExecutionState.APPROVED:
            raise ExecutionApprovalError("order is not approved for live submission")
        if not decision.allowed:
            raise ExecutionApprovalError("the deterministic pre-trade decision is not allowed")
        if decision.intent_id != record.intent_id:
            raise ExecutionApprovalError("pre-trade decision does not match the approved order")
        if decision.intent_fingerprint != order_intent_fingerprint(request.intent):
            raise ExecutionApprovalError(
                "pre-trade gates did not evaluate this exact order intent"
            )
        age = timestamp - decision.evaluated_at
        if age < timedelta(0) or age > timedelta(seconds=self.max_pretrade_age_seconds):
            raise ExecutionApprovalError("pre-trade decision is stale; create and approve a fresh proposal")
        if execution_fingerprint(request, decision) != record.fingerprint:
            raise ExecutionApprovalError("order or gate evidence changed after approval")
        if json.dumps(request.to_payload(), sort_keys=True, separators=(",", ":")) != record.request_json:
            raise ExecutionApprovalError("request does not match the persisted proposal")

        # begin_submit checks the kill switch again in the same DB transaction
        # that claims the order, closing the check/submit race within this store.
        submitting = self.repository.begin_submit(
            order_id, workspace_id=workspace_id, now=timestamp
        )
        try:
            receipt = adapter.submit_order(
                request,
                client_order_id=submitting.client_order_id,
            )
            self._validate_receipt(request, submitting.client_order_id, receipt)
            return self.repository.record_receipt(
                order_id, receipt, workspace_id=workspace_id
            )
        except Exception as exc:
            # A timeout may happen after the venue accepted the order. Never blindly retry.
            current = self.repository.get(order_id, workspace_id=workspace_id)
            if current.state is ExecutionState.SUBMITTING:
                failure_time = max(datetime.now(UTC), timestamp)
                self.repository.mark_unknown(
                    order_id,
                    workspace_id=workspace_id,
                    now=failure_time,
                    reason_code=type(exc).__name__,
                )
            raise ExecutionSubmissionUnknown(
                "broker submission outcome is uncertain; reconcile the stable client_order_id"
            ) from exc

    def reconcile(
        self,
        order_id: str,
        adapter: BrokerAdapter,
        *,
        workspace_id: str,
    ) -> ExecutionRecord:
        """Fetch venue state by stable client ID; never creates a second order."""
        record = self.repository.get(order_id, workspace_id=workspace_id)
        if record.state not in {
            ExecutionState.SUBMITTING,
            ExecutionState.UNKNOWN,
            ExecutionState.SUBMITTED,
            ExecutionState.PARTIALLY_FILLED,
        }:
            raise ExecutionStateError("order is not in a reconcilable state")
        receipt = adapter.fetch_order(client_order_id=record.client_order_id)
        if not isinstance(receipt, BrokerOrderReceipt):
            raise TypeError("broker adapter must return a BrokerOrderReceipt")
        if receipt.client_order_id != record.client_order_id:
            raise ValueError("reconciliation receipt client_order_id mismatch")
        return self.repository.record_receipt(
            order_id, receipt, workspace_id=workspace_id
        )

    def cancel(
        self,
        order_id: str,
        adapter: BrokerAdapter,
        *,
        workspace_id: str,
        actor_id: str,
        actor_type: str = "human",
    ) -> ExecutionRecord:
        """Human-initiated cancellation of the unfilled remainder."""
        if actor_type != "human" or not actor_id.strip():
            raise PermissionError("only an identified human operator can cancel a live order")
        record = self.repository.get(order_id, workspace_id=workspace_id)
        if record.state not in {
            ExecutionState.SUBMITTED,
            ExecutionState.PARTIALLY_FILLED,
            ExecutionState.UNKNOWN,
        }:
            raise ExecutionApprovalError("order is not eligible for cancellation")
        receipt = adapter.cancel_order(client_order_id=record.client_order_id)
        if not isinstance(receipt, BrokerOrderReceipt):
            raise TypeError("broker adapter must return a BrokerOrderReceipt")
        if receipt.client_order_id != record.client_order_id:
            raise ValueError("cancellation receipt client_order_id mismatch")
        return self.repository.record_receipt(
            order_id, receipt, workspace_id=workspace_id
        )

    @staticmethod
    def _validate_receipt(
        request: ExecutionRequest,
        client_order_id: str,
        receipt: BrokerOrderReceipt,
    ) -> None:
        if not isinstance(receipt, BrokerOrderReceipt):
            raise TypeError("broker adapter must return a BrokerOrderReceipt")
        if receipt.client_order_id != client_order_id:
            raise ValueError("broker receipt client_order_id does not match the submitted order")
        if receipt.executed_quantity > request.intent.quantity:
            raise ValueError("broker reported executed quantity above the approved request")
