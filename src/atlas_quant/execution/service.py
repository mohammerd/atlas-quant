"""Human-approved execution orchestration over host-injected broker adapters."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.execution.adapters import BrokerAdapter
from atlas_quant.execution.contracts import (
    BrokerFill,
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


class ExecutionFillReconciliationIncomplete(ExecutionSubmissionUnknown):
    """Order status is known, but provider fills have not been fully reconciled."""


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
        account_connection_id: str | None = None,
        account_credential_fingerprint: str | None = None,
        account_evidence: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Persist a workspace-scoped proposal; this method cannot contact a venue."""
        if (account_connection_id is None) != (account_credential_fingerprint is None):
            raise ValueError("account connection and credential fingerprint must be supplied together")
        if account_connection_id is not None and (
            not account_connection_id.strip()
            or len(account_connection_id) > 128
            or len(account_credential_fingerprint or "") != 64
            or any(char not in "0123456789abcdef" for char in account_credential_fingerprint or "")
        ):
            raise ValueError("account binding must contain a valid connection ID and SHA-256 fingerprint")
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
        fingerprint = execution_fingerprint(request, decision, account_evidence=account_evidence)
        request_json = json.dumps(
            request.to_payload(), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        pretrade_payload = decision.to_payload()
        if account_evidence is not None:
            if not isinstance(account_evidence, dict):
                raise TypeError("account_evidence must be a JSON object")
            try:
                json.dumps(
                    account_evidence,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
            except (TypeError, ValueError):
                raise ValueError("account_evidence must contain finite JSON-compatible values") from None
            pretrade_payload["account_evidence"] = account_evidence
        pretrade_json = json.dumps(
            pretrade_payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        order_id = str(uuid.uuid4())
        return self.repository.create(
            order_id=order_id,
            workspace_id=workspace_id,
            intent_id=request.intent.intent_id,
            client_order_id=f"aq-{uuid.uuid4().hex[:28]}",
            fingerprint=fingerprint,
            request_json=request_json,
            pretrade_json=pretrade_json,
            allowed=decision.allowed,
            account_connection_id=account_connection_id,
            account_credential_fingerprint=account_credential_fingerprint,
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
        account_connection_id: str | None = None,
        account_credential_fingerprint: str | None = None,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Record a human approval bound to the exact order and exchange account."""
        if (account_connection_id is None) != (account_credential_fingerprint is None):
            raise ValueError("account connection and credential fingerprint must be supplied together")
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
                account_connection_id=account_connection_id,
                account_credential_fingerprint=account_credential_fingerprint,
            )
        except ExecutionStateError as exc:
            raise ExecutionApprovalError(str(exc)) from exc

    def approve_under_mandate(
        self,
        order_id: str,
        request: ExecutionRequest,
        decision: PreTradeDecision,
        mandate,
        authorization,
        *,
        workspace_id: str,
        account_connection_id: str,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Authorize an order under a verified, human-approved standing mandate.

        This is the autonomous-agent path. It does not simulate a new human
        click per order: it verifies the immutable human-approved mandate,
        the exact order/risk fingerprints and the deterministic mandate result.
        """
        from atlas_quant.execution.mandates import MandateAuthorization, TradingMandate

        timestamp = self._now(now)
        if not isinstance(mandate, TradingMandate):
            raise TypeError("mandate must be a TradingMandate")
        if not isinstance(authorization, MandateAuthorization):
            raise TypeError("authorization must be a MandateAuthorization")
        if mandate.approved_actor_type != "human" or not mandate.approved_by.strip():
            raise ExecutionApprovalError("standing authority must originate from a human-approved mandate")
        if mandate.workspace_id != workspace_id:
            raise ExecutionApprovalError("mandate does not belong to this workspace")
        if mandate.revoked_at is not None and mandate.revoked_at <= timestamp:
            raise ExecutionApprovalError("trading mandate has been revoked")
        if not mandate.valid_from <= timestamp < mandate.expires_at:
            raise ExecutionApprovalError("trading mandate is outside its validity window")
        expected_fingerprint = execution_fingerprint(request, decision)
        if not decision.allowed:
            raise ExecutionApprovalError("deterministic pre-trade checks did not pass")
        if not authorization.allowed:
            raise ExecutionApprovalError(
                "trading mandate blocked this order: " + ", ".join(authorization.rejection_codes)
            )
        if (
            not isinstance(account_connection_id, str)
            or not account_connection_id.strip()
            or mandate.account_connection_id is None
            or mandate.account_connection_id != account_connection_id
            or authorization.account_connection_id != account_connection_id
            or authorization.account_credential_fingerprint != mandate.account_credential_fingerprint
        ):
            raise ExecutionApprovalError(
                "standing mandate authorization is not bound to this exact exchange account"
            )
        if (
            authorization.mandate_id != mandate.mandate_id
            or authorization.mandate_fingerprint != mandate.fingerprint
            or authorization.intent_fingerprint != order_intent_fingerprint(request.intent)
            or authorization.request_fingerprint != expected_fingerprint
        ):
            raise ExecutionApprovalError("mandate authorization does not match this exact order")
        if authorization.evaluated_at > timestamp or (
            timestamp - authorization.evaluated_at
        ).total_seconds() > mandate.max_pretrade_age_seconds:
            raise ExecutionApprovalError("mandate authorization is stale")
        record = self.repository.get(order_id, workspace_id=workspace_id)
        if record.fingerprint != expected_fingerprint or record.intent_id != request.intent.intent_id:
            raise ExecutionApprovalError("order differs from the persisted proposal")
        expires_at = min(
            mandate.expires_at,
            timestamp + timedelta(seconds=min(self.approval_ttl_seconds, mandate.max_pretrade_age_seconds)),
        )
        try:
            return self.repository.approve(
                order_id=order_id,
                workspace_id=workspace_id,
                fingerprint=record.fingerprint,
                actor_id=mandate.approved_by,
                actor_type="mandate",
                approved_at=timestamp,
                expires_at=expires_at,
                account_connection_id=account_connection_id,
                account_credential_fingerprint=mandate.account_credential_fingerprint,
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

    def _reconcile_provider_fills(
        self,
        order_id: str,
        record: ExecutionRecord,
        receipt: BrokerOrderReceipt,
        adapter: BrokerAdapter,
        *,
        workspace_id: str,
        instrument_id: str,
    ) -> ExecutionRecord:
        """Persist provider fills and require them to sum to cumulative executed quantity."""
        if receipt.venue_order_id is None:
            if receipt.executed_quantity == 0:
                return record
            raise ExecutionFillReconciliationIncomplete(
                "provider receipt contains executions but omitted its venue order ID"
            )
        try:
            fills = adapter.fetch_fills(
                client_order_id=record.client_order_id,
                venue_order_id=receipt.venue_order_id,
                symbol=instrument_id,
            )
            if not isinstance(fills, tuple) or any(not isinstance(fill, BrokerFill) for fill in fills):
                raise TypeError("broker adapter must return a tuple of BrokerFill values")
            self.repository.record_fills(order_id, fills, workspace_id=workspace_id)
            persisted_fills = self.repository.list_fills(order_id, workspace_id=workspace_id)
        except Exception as exc:
            raise ExecutionFillReconciliationIncomplete(
                "provider fill history could not be completely reconciled"
            ) from exc
        reconciled_quantity = sum(
            (fill.quantity for fill in persisted_fills), Decimal("0")
        )
        if reconciled_quantity != receipt.executed_quantity:
            raise ExecutionFillReconciliationIncomplete(
                "persisted fill quantity does not equal the provider order's cumulative executed quantity"
            )
        return record

    @staticmethod
    def _require_adapter_account(record: ExecutionRecord, adapter: BrokerAdapter) -> None:
        """Ensure an account-bound order cannot be sent through a different adapter."""
        if record.account_connection_id is None:
            return
        adapter_account_id = getattr(adapter, "account_connection_id", None)
        adapter_credential_fingerprint = getattr(
            adapter, "account_credential_fingerprint", None
        )
        if (
            adapter_account_id != record.account_connection_id
            or record.account_credential_fingerprint is None
            or adapter_credential_fingerprint != record.account_credential_fingerprint
        ):
            raise ExecutionApprovalError(
                "execution adapter does not match the exchange account credentials bound to this order"
            )

    def submit(
        self,
        order_id: str,
        request: ExecutionRequest,
        decision: PreTradeDecision,
        adapter: BrokerAdapter,
        *,
        workspace_id: str,
        account_evidence: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> ExecutionRecord:
        """Submit once after approval; uncertain results are reconciled, not retried."""
        timestamp = self._now(now)
        if self.repository.is_halted(workspace_id):
            raise ExecutionHalted("live execution is halted for this workspace")
        record = self.repository.get(order_id, workspace_id=workspace_id)
        self._require_adapter_account(record, adapter)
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
        if execution_fingerprint(request, decision, account_evidence=account_evidence) != record.fingerprint:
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
            updated = self.repository.record_receipt(
                order_id, receipt, workspace_id=workspace_id
            )
            return self._reconcile_provider_fills(
                order_id,
                updated,
                receipt,
                adapter,
                workspace_id=workspace_id,
                instrument_id=request.intent.proposal.instrument_id,
            )
        except ExecutionFillReconciliationIncomplete:
            raise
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
        self._require_adapter_account(record, adapter)
        if record.state not in {
            ExecutionState.SUBMITTING,
            ExecutionState.UNKNOWN,
            ExecutionState.SUBMITTED,
            ExecutionState.PARTIALLY_FILLED,
        }:
            raise ExecutionStateError("order is not in a reconcilable state")
        request_payload = json.loads(record.request_json)
        instrument_id = str(request_payload.get("instrument_id", ""))
        if not instrument_id:
            raise ExecutionStateError("persisted request omitted its instrument identifier")
        receipt = adapter.fetch_order(
            client_order_id=record.client_order_id,
            symbol=instrument_id,
        )
        if not isinstance(receipt, BrokerOrderReceipt):
            raise TypeError("broker adapter must return a BrokerOrderReceipt")
        if receipt.client_order_id != record.client_order_id:
            raise ValueError("reconciliation receipt client_order_id mismatch")
        updated = self.repository.record_receipt(
            order_id, receipt, workspace_id=workspace_id
        )
        return self._reconcile_provider_fills(
            order_id,
            updated,
            receipt,
            adapter,
            workspace_id=workspace_id,
            instrument_id=instrument_id,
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
        self._require_adapter_account(record, adapter)
        if record.state not in {
            ExecutionState.SUBMITTED,
            ExecutionState.PARTIALLY_FILLED,
            ExecutionState.UNKNOWN,
        }:
            raise ExecutionApprovalError("order is not eligible for cancellation")
        request_payload = json.loads(record.request_json)
        instrument_id = str(request_payload.get("instrument_id", ""))
        if not instrument_id:
            raise ExecutionStateError("persisted request omitted its instrument identifier")
        receipt = adapter.cancel_order(
            client_order_id=record.client_order_id,
            symbol=instrument_id,
        )
        if not isinstance(receipt, BrokerOrderReceipt):
            raise TypeError("broker adapter must return a BrokerOrderReceipt")
        if receipt.client_order_id != record.client_order_id:
            raise ValueError("cancellation receipt client_order_id mismatch")
        updated = self.repository.record_receipt(
            order_id, receipt, workspace_id=workspace_id
        )
        return self._reconcile_provider_fills(
            order_id,
            updated,
            receipt,
            adapter,
            workspace_id=workspace_id,
            instrument_id=instrument_id,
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
