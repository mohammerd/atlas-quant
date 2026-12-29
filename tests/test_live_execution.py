from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import (
    ComplianceDecision,
    Side,
    TradeProposal,
    TransactionKind,
)
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
    BrokerOrderReceipt,
    BrokerOrderStatus,
    ExecutionRequest,
    ExecutionState,
    OrderType,
)
from atlas_quant.execution.mandates import (
    MandateAccountSnapshot,
    TradingMandate,
    authorize_mandated_order,
)
from atlas_quant.execution.repository import (
    ExecutionHalted,
    ExecutionIntegrityError,
    SQLiteExecutionRepository,
)
from atlas_quant.execution.service import (
    ExecutionApprovalError,
    ExecutionService,
    ExecutionSubmissionUnknown,
)
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import OrderIntent, RiskDecision, RiskOutcome
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint


NOW = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
WORKSPACE = "workspace-test"


def _request(
    *, side: Side = Side.BUY, intent_id: str = "intent-001",
    quantity: Decimal = Decimal("0.01"),
) -> ExecutionRequest:
    intent = OrderIntent(
        intent_id=intent_id,
        proposal=TradeProposal(
            instrument_id="BTC/USDT",
            asset_class=AssetClass.CRYPTO,
            side=side,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
            ownership_confirmed=side is Side.SELL,
            possession_confirmed=True,
        ),
        quantity=quantity,
        quote_currency="USDT",
        strategy_id="manual",
        strategy_version="0.1",
        proposed_at=NOW,
        reference_price=Decimal("90000"),
    )
    return ExecutionRequest(intent)


def _decision(request: ExecutionRequest, *, allowed: bool = True) -> PreTradeDecision:
    compliance = ComplianceDecision(
        policy_checks_passed=allowed,
        code="approved" if allowed else "policy_blocked",
        explanation="test fixture",
        policy_version="test-policy",
        review_required=False,
    )
    risk = RiskDecision(
        decision_id=f"risk-{request.intent.intent_id}",
        intent_id=request.intent.intent_id,
        outcome=RiskOutcome.APPROVED if allowed else RiskOutcome.REJECTED,
        evaluated_at=NOW,
        policy_version="test-risk",
        applied_rules=("cash-check",),
        rejection_codes=() if allowed else ("risk_blocked",),
        explanation="test fixture",
    )
    return PreTradeDecision(
        decision_id=f"gate-{request.intent.intent_id}",
        intent_id=request.intent.intent_id,
        evaluated_at=NOW,
        compliance_decision=compliance,
        risk_decision=risk,
        review=None,
        allowed=allowed,
        intent_fingerprint=order_intent_fingerprint(request.intent),
    )


class FakeBroker:
    def __init__(
        self,
        *,
        fail_submit: bool = False,
        account_connection_id: str | None = None,
    ) -> None:
        self.fail_submit = fail_submit
        self.account_connection_id = account_connection_id
        self.account_credential_fingerprint: str | None = None
        self.submissions = 0
        self.receipts: dict[str, BrokerOrderReceipt] = {}
        self.fills: dict[str, tuple[BrokerFill, ...]] = {}

    def submit_order(
        self, request: ExecutionRequest, *, client_order_id: str
    ) -> BrokerOrderReceipt:
        self.submissions += 1
        if self.fail_submit:
            raise TimeoutError("simulated network timeout")
        receipt = BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="venue-123",
            status=BrokerOrderStatus.OPEN,
            updated_at=NOW,
        )
        self.receipts[client_order_id] = receipt
        return receipt

    def fetch_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        return self.receipts[client_order_id]

    def cancel_order(self, *, client_order_id: str, symbol: str) -> BrokerOrderReceipt:
        receipt = BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="venue-123",
            status=BrokerOrderStatus.CANCELLED,
            updated_at=NOW + timedelta(seconds=1),
        )
        self.receipts[client_order_id] = receipt
        return receipt

    def fetch_fills(
        self,
        *,
        client_order_id: str,
        venue_order_id: str,
        symbol: str,
    ) -> tuple[BrokerFill, ...]:
        return self.fills.get(client_order_id, ())


def _service(tmp_path):
    repository = SQLiteExecutionRepository(tmp_path / "execution.sqlite")
    return ExecutionService(repository), repository


def _approved_order(service: ExecutionService, request: ExecutionRequest):
    decision = _decision(request)
    proposal = service.propose(
        request, decision, workspace_id=WORKSPACE, now=NOW
    )
    service.approve(
        proposal.order_id,
        workspace_id=WORKSPACE,
        fingerprint=proposal.fingerprint,
        actor_id="operator-1",
        now=NOW,
    )
    return proposal, decision


def test_proposal_rejects_same_id_with_different_order_parameters(tmp_path) -> None:
    service, _ = _service(tmp_path)
    evaluated_request = _request(quantity=Decimal("0.01"))
    decision = _decision(evaluated_request)
    altered_request = _request(quantity=Decimal("0.02"))

    with pytest.raises(ValueError, match="exact order intent"):
        service.propose(
            altered_request, decision, workspace_id=WORKSPACE, now=NOW
        )


def test_submission_rejects_order_changed_after_approval(tmp_path) -> None:
    service, _ = _service(tmp_path)
    evaluated_request = _request(quantity=Decimal("0.01"))
    proposal, decision = _approved_order(service, evaluated_request)
    altered_request = _request(quantity=Decimal("0.02"))
    broker = FakeBroker()

    with pytest.raises(ExecutionApprovalError, match="exact order intent"):
        service.submit(
            proposal.order_id, altered_request, decision, broker,
            workspace_id=WORKSPACE, now=NOW,
        )
    assert broker.submissions == 0


def test_proposal_is_not_submitted_without_human_approval(tmp_path) -> None:
    service, repository = _service(tmp_path)
    request = _request()
    decision = _decision(request)
    proposal = service.propose(
        request, decision, workspace_id=WORKSPACE, now=NOW
    )
    broker = FakeBroker()

    assert proposal.state is ExecutionState.AWAITING_APPROVAL
    assert broker.submissions == 0
    with pytest.raises(ExecutionApprovalError):
        service.submit(
            proposal.order_id, request, decision, broker,
            workspace_id=WORKSPACE, now=NOW,
        )
    assert broker.submissions == 0
    assert repository.verify_audit_chain(
        proposal.order_id, workspace_id=WORKSPACE
    )


def test_only_human_can_approve_and_fingerprint_is_bound(tmp_path) -> None:
    service, _ = _service(tmp_path)
    request = _request()
    decision = _decision(request)
    proposal = service.propose(
        request, decision, workspace_id=WORKSPACE, now=NOW
    )

    with pytest.raises(ExecutionApprovalError):
        service.approve(
            proposal.order_id,
            workspace_id=WORKSPACE,
            fingerprint=proposal.fingerprint,
            actor_id="trader-agent",
            actor_type="agent",
            now=NOW,
        )
    with pytest.raises(ExecutionIntegrityError):
        service.approve(
            proposal.order_id,
            workspace_id=WORKSPACE,
            fingerprint="0" * 64,
            actor_id="operator-1",
            now=NOW,
        )


def test_approved_order_uses_stable_idempotency_key_and_reconciles(tmp_path) -> None:
    service, repository = _service(tmp_path)
    request = _request()
    proposal, decision = _approved_order(service, request)
    broker = FakeBroker()

    submitted = service.submit(
        proposal.order_id, request, decision, broker,
        workspace_id=WORKSPACE, now=NOW,
    )
    assert submitted.state is ExecutionState.SUBMITTED
    assert broker.submissions == 1
    assert submitted.client_order_id.startswith("aq-")
    assert len(submitted.client_order_id) <= 32
    assert repository.verify_audit_chain(
        proposal.order_id, workspace_id=WORKSPACE
    )

    reconciled = service.reconcile(
        proposal.order_id, broker, workspace_id=WORKSPACE
    )
    assert reconciled.state is ExecutionState.SUBMITTED
    assert broker.submissions == 1


def test_timeout_is_unknown_and_is_not_blindly_retried(tmp_path) -> None:
    service, repository = _service(tmp_path)
    request = _request()
    proposal, decision = _approved_order(service, request)
    broker = FakeBroker(fail_submit=True)

    with pytest.raises(ExecutionSubmissionUnknown):
        service.submit(
            proposal.order_id, request, decision, broker,
            workspace_id=WORKSPACE, now=NOW,
        )
    assert repository.get(
        proposal.order_id, workspace_id=WORKSPACE
    ).state is ExecutionState.UNKNOWN
    assert broker.submissions == 1
    with pytest.raises(ExecutionApprovalError):
        service.submit(
            proposal.order_id, request, decision, broker,
            workspace_id=WORKSPACE, now=NOW,
        )
    assert broker.submissions == 1


def test_timeout_after_venue_acceptance_can_reconcile_earlier_receipt(tmp_path) -> None:
    class AcceptedThenTimedOutBroker(FakeBroker):
        def submit_order(
            self, request: ExecutionRequest, *, client_order_id: str
        ) -> BrokerOrderReceipt:
            self.submissions += 1
            receipt = BrokerOrderReceipt(
                client_order_id=client_order_id,
                venue_order_id="venue-accepted",
                status=BrokerOrderStatus.OPEN,
                updated_at=NOW,
            )
            self.receipts[client_order_id] = receipt
            raise TimeoutError("venue accepted order but acknowledgement timed out")

    service, repository = _service(tmp_path)
    request = _request()
    proposal, decision = _approved_order(service, request)
    broker = AcceptedThenTimedOutBroker()

    with pytest.raises(ExecutionSubmissionUnknown):
        service.submit(
            proposal.order_id, request, decision, broker,
            workspace_id=WORKSPACE, now=NOW,
        )

    unknown = repository.get(proposal.order_id, workspace_id=WORKSPACE)
    assert unknown.state is ExecutionState.UNKNOWN
    reconciled = service.reconcile(
        proposal.order_id, broker, workspace_id=WORKSPACE
    )
    assert reconciled.state is ExecutionState.SUBMITTED
    assert reconciled.updated_at >= unknown.updated_at
    assert broker.submissions == 1
    assert repository.verify_audit_chain(
        proposal.order_id, workspace_id=WORKSPACE
    )


def test_stale_pretrade_result_cannot_be_submitted(tmp_path) -> None:
    service, _ = _service(tmp_path)
    request = _request()
    proposal, decision = _approved_order(service, request)
    broker = FakeBroker()

    with pytest.raises(ExecutionApprovalError):
        service.submit(
            proposal.order_id, request, decision, broker,
            workspace_id=WORKSPACE, now=NOW + timedelta(seconds=61),
        )
    assert broker.submissions == 0


def test_blocked_pretrade_cannot_be_approved_or_submitted(tmp_path) -> None:
    service, _ = _service(tmp_path)
    request = _request()
    decision = _decision(request, allowed=False)
    proposal = service.propose(
        request, decision, workspace_id=WORKSPACE, now=NOW
    )

    assert proposal.state is ExecutionState.BLOCKED
    with pytest.raises(ExecutionApprovalError):
        service.approve(
            proposal.order_id,
            workspace_id=WORKSPACE,
            fingerprint=proposal.fingerprint,
            actor_id="operator-1",
            now=NOW,
        )


def test_kill_switch_blocks_submission_and_is_workspace_scoped(tmp_path) -> None:
    service, repository = _service(tmp_path)
    request = _request()
    proposal, decision = _approved_order(service, request)
    service.halt(
        WORKSPACE, actor_id="operator-1", reason="manual emergency stop", now=NOW
    )
    assert repository.is_halted(WORKSPACE)
    assert repository.verify_halt_history(WORKSPACE)
    assert not repository.is_halted("another-workspace")
    with pytest.raises(ExecutionHalted):
        service.submit(
            proposal.order_id, request, decision, FakeBroker(),
            workspace_id=WORKSPACE, now=NOW,
        )
    service.resume(
        WORKSPACE, actor_id="operator-1", reason="operator reviewed", now=NOW
    )
    assert not repository.is_halted(WORKSPACE)
    assert repository.verify_halt_history(WORKSPACE)


def test_agents_cannot_change_kill_switch(tmp_path) -> None:
    service, _ = _service(tmp_path)
    with pytest.raises(PermissionError):
        service.halt(
            WORKSPACE, actor_id="trader-agent", actor_type="agent",
            reason="agent request", now=NOW,
        )


def test_reconcile_persists_idempotent_provider_fills_and_fee_assets(tmp_path) -> None:
    service, repository = _service(tmp_path)
    request = _request()
    proposal, _decision_value = _approved_order(service, request)
    broker = FakeBroker()
    service.submit(
        proposal.order_id, request, _decision(request), broker,
        workspace_id=WORKSPACE, now=NOW,
    )
    receipt = BrokerOrderReceipt(
        client_order_id=proposal.client_order_id,
        venue_order_id="venue-123",
        status=BrokerOrderStatus.PARTIALLY_FILLED,
        updated_at=NOW + timedelta(seconds=2),
        executed_quantity=Decimal("0.004"),
        average_price=Decimal("90000"),
    )
    broker.receipts[proposal.client_order_id] = receipt
    broker.fills[proposal.client_order_id] = (
        BrokerFill(
            provider="binance_spot",
            provider_fill_id="trade-100",
            venue_order_id="venue-123",
            client_order_id=proposal.client_order_id,
            instrument_id="BTC/USDT",
            side=Side.BUY,
            quantity=Decimal("0.002"),
            price=Decimal("89990"),
            fees=(BrokerFee(currency="BNB", amount=Decimal("0.00001")),),
            executed_at=NOW + timedelta(seconds=1),
        ),
        BrokerFill(
            provider="binance_spot",
            provider_fill_id="trade-101",
            venue_order_id="venue-123",
            client_order_id=proposal.client_order_id,
            instrument_id="BTC/USDT",
            side=Side.BUY,
            quantity=Decimal("0.002"),
            price=Decimal("90010"),
            fees=(BrokerFee(currency="USDT", amount=Decimal("0.02")),),
            executed_at=NOW + timedelta(seconds=2),
        ),
    )

    first = service.reconcile(proposal.order_id, broker, workspace_id=WORKSPACE)
    second = service.reconcile(proposal.order_id, broker, workspace_id=WORKSPACE)
    stored = repository.list_fills(proposal.order_id, workspace_id=WORKSPACE)

    assert first.state is ExecutionState.PARTIALLY_FILLED
    assert second.state is ExecutionState.PARTIALLY_FILLED
    assert len(stored) == 2
    assert sum((fill.quantity for fill in stored), Decimal("0")) == receipt.executed_quantity
    assert stored[0].fees[0].currency == "BNB"
    assert stored[1].fees[0].currency == "USDT"
    assert repository.verify_audit_chain(proposal.order_id, workspace_id=WORKSPACE)


def test_reconcile_rejects_incomplete_fill_history_without_claiming_complete(tmp_path) -> None:
    from atlas_quant.execution.service import ExecutionFillReconciliationIncomplete

    service, repository = _service(tmp_path)
    request = _request()
    proposal, _decision_value = _approved_order(service, request)
    broker = FakeBroker()
    service.submit(
        proposal.order_id, request, _decision(request), broker,
        workspace_id=WORKSPACE, now=NOW,
    )
    broker.receipts[proposal.client_order_id] = BrokerOrderReceipt(
        client_order_id=proposal.client_order_id,
        venue_order_id="venue-123",
        status=BrokerOrderStatus.PARTIALLY_FILLED,
        updated_at=NOW + timedelta(seconds=2),
        executed_quantity=Decimal("0.004"),
        average_price=Decimal("90000"),
    )
    broker.fills[proposal.client_order_id] = (
        BrokerFill(
            provider="binance_spot",
            provider_fill_id="trade-incomplete",
            venue_order_id="venue-123",
            client_order_id=proposal.client_order_id,
            instrument_id="BTC/USDT",
            side=Side.BUY,
            quantity=Decimal("0.002"),
            price=Decimal("90000"),
            fees=(),
            executed_at=NOW + timedelta(seconds=1),
        ),
    )
    with pytest.raises(ExecutionFillReconciliationIncomplete, match="does not equal"):
        service.reconcile(proposal.order_id, broker, workspace_id=WORKSPACE)
    assert len(repository.list_fills(proposal.order_id, workspace_id=WORKSPACE)) == 1


def test_fill_identity_cannot_be_reused_with_different_fee_content(tmp_path) -> None:
    service, repository = _service(tmp_path)
    request = _request()
    proposal, _decision_value = _approved_order(service, request)
    broker = FakeBroker()
    service.submit(
        proposal.order_id, request, _decision(request), broker,
        workspace_id=WORKSPACE, now=NOW,
    )
    partial = BrokerOrderReceipt(
        client_order_id=proposal.client_order_id,
        venue_order_id="venue-123",
        status=BrokerOrderStatus.PARTIALLY_FILLED,
        updated_at=NOW + timedelta(seconds=2),
        executed_quantity=Decimal("0.002"),
        average_price=Decimal("90000"),
    )
    repository.record_receipt(proposal.order_id, partial, workspace_id=WORKSPACE)
    original = BrokerFill(
        provider="binance_spot",
        provider_fill_id="duplicate-id",
        venue_order_id="venue-123",
        client_order_id=proposal.client_order_id,
        instrument_id="BTC/USDT",
        side=Side.BUY,
        quantity=Decimal("0.002"),
        price=Decimal("90000"),
        fees=(BrokerFee(currency="BNB", amount=Decimal("0.00001")),),
        executed_at=NOW + timedelta(seconds=1),
    )
    repository.record_fills(proposal.order_id, (original,), workspace_id=WORKSPACE)
    changed = replace(
        original,
        fees=(BrokerFee(currency="BNB", amount=Decimal("0.00002")),),
    )
    with pytest.raises(ExecutionIntegrityError, match="reused with different contents"):
        repository.record_fills(proposal.order_id, (changed,), workspace_id=WORKSPACE)


def test_human_can_cancel_an_open_order(tmp_path) -> None:
    service, _ = _service(tmp_path)
    request = _request()
    proposal, decision = _approved_order(service, request)
    broker = FakeBroker()
    service.submit(
        proposal.order_id, request, decision, broker,
        workspace_id=WORKSPACE, now=NOW,
    )
    cancelled = service.cancel(
        proposal.order_id, broker, workspace_id=WORKSPACE,
        actor_id="operator-1",
    )
    assert cancelled.state is ExecutionState.CANCELLED


def test_cancel_requires_human_actor(tmp_path) -> None:
    service, _ = _service(tmp_path)
    request = _request()
    proposal, decision = _approved_order(service, request)
    broker = FakeBroker()
    service.submit(
        proposal.order_id, request, decision, broker,
        workspace_id=WORKSPACE, now=NOW,
    )
    with pytest.raises(PermissionError):
        service.cancel(
            proposal.order_id, broker, workspace_id=WORKSPACE,
            actor_id="trader-agent", actor_type="agent",
        )


def test_execution_storage_is_workspace_isolated(tmp_path) -> None:
    service, repository = _service(tmp_path)
    request = _request()
    decision = _decision(request)
    proposal = service.propose(
        request, decision, workspace_id=WORKSPACE, now=NOW
    )
    with pytest.raises(KeyError):
        repository.get(proposal.order_id, workspace_id="other-workspace")
    with pytest.raises(KeyError):
        service.approve(
            proposal.order_id,
            workspace_id="other-workspace",
            fingerprint=proposal.fingerprint,
            actor_id="operator-2",
            now=NOW,
        )


def test_execution_request_rejects_non_spot_and_unfunded_actions() -> None:
    with pytest.raises(ValueError):
        intent = OrderIntent(
            intent_id="futures-001",
            proposal=TradeProposal(
                instrument_id="BTC/USDT",
                asset_class=AssetClass.CRYPTO,
                side=Side.BUY,
                transaction_kind=TransactionKind.FUTURE,
                cash_funded=True,
            ),
            quantity=Decimal("1"),
            quote_currency="USDT",
            strategy_id="manual",
            strategy_version="0.1",
            proposed_at=NOW,
        )
        ExecutionRequest(intent)

    with pytest.raises(ValueError):
        intent = OrderIntent(
            intent_id="borrowed-001",
            proposal=TradeProposal(
                instrument_id="BTC/USDT",
                asset_class=AssetClass.CRYPTO,
                side=Side.BUY,
                transaction_kind=TransactionKind.SPOT,
                cash_funded=False,
                borrowed_funds=True,
            ),
            quantity=Decimal("1"),
            quote_currency="USDT",
            strategy_id="manual",
            strategy_version="0.1",
            proposed_at=NOW,
        )
        ExecutionRequest(intent)


def test_limit_order_requires_positive_price() -> None:
    request = _request()
    with pytest.raises(ValueError):
        ExecutionRequest(request.intent, order_type=OrderType.LIMIT)
    with pytest.raises(ValueError):
        ExecutionRequest(
            request.intent,
            order_type=OrderType.LIMIT,
            limit_price=Decimal("0"),
        )


def test_partial_fill_reconciliation_cannot_lose_reported_execution(tmp_path) -> None:
    service, repository = _service(tmp_path)
    request = _request()
    proposal, decision = _approved_order(service, request)
    broker = FakeBroker()
    service.submit(
        proposal.order_id, request, decision, broker,
        workspace_id=WORKSPACE, now=NOW,
    )

    partial = BrokerOrderReceipt(
        client_order_id=proposal.client_order_id,
        venue_order_id="venue-123",
        status=BrokerOrderStatus.PARTIALLY_FILLED,
        updated_at=NOW + timedelta(seconds=2),
        executed_quantity=Decimal("0.004"),
        average_price=Decimal("90100"),
    )
    record = repository.record_receipt(
        proposal.order_id, partial, workspace_id=WORKSPACE
    )
    assert record.state is ExecutionState.PARTIALLY_FILLED

    stale_open = BrokerOrderReceipt(
        client_order_id=proposal.client_order_id,
        venue_order_id="venue-123",
        status=BrokerOrderStatus.OPEN,
        updated_at=NOW + timedelta(seconds=3),
    )
    with pytest.raises(ExecutionIntegrityError):
        repository.record_receipt(
            proposal.order_id, stale_open, workspace_id=WORKSPACE
        )
def test_human_approved_standing_mandate_can_authorize_bounded_agent_order(tmp_path):
    service, repository = _service(tmp_path)
    request = _request()
    decision = _decision(request)
    mandate = TradingMandate(
        mandate_id="mandate-agent-001",
        workspace_id=WORKSPACE,
        strategy_id="manual",
        strategy_version="0.1",
        instrument_ids=("BTC/USDT",),
        allowed_sides=(Side.BUY,),
        allowed_order_types=(OrderType.MARKET,),
        allowed_time_in_force=("GTC",),
        quote_currency="USDT",
        max_order_notional=Decimal("1000"),
        max_position_notional=Decimal("1500"),
        max_gross_exposure=Decimal("2000"),
        max_daily_loss=Decimal("100"),
        max_slippage_bps=Decimal("50"),
        max_orders_per_day=10,
        max_market_data_age_seconds=30,
        max_pretrade_age_seconds=60,
        valid_from=NOW - timedelta(minutes=1),
        expires_at=NOW + timedelta(days=1),
        approved_by="human-owner-001",
        approved_at=NOW - timedelta(seconds=1),
        account_connection_id="connection-test-001",
        account_credential_fingerprint="a" * 64,
    )
    snapshot = MandateAccountSnapshot(
        quote_currency="USDT",
        current_price=Decimal("90000"),
        market_data_at=NOW,
        available_quote_balance=Decimal("2000"),
        current_position_notional=Decimal("0"),
        current_gross_exposure=Decimal("0"),
        daily_loss=Decimal("0"),
        orders_today=0,
        account_connection_id="connection-test-001",
        account_credential_fingerprint="a" * 64,
    )
    authorization = authorize_mandated_order(
        mandate, request, decision, snapshot,
        workspace_id=WORKSPACE, now=NOW,
        account_connection_id="connection-test-001",
    )
    assert authorization.allowed is True
    assert authorization.account_connection_id == "connection-test-001"
    assert authorization.account_credential_fingerprint == "a" * 64

    proposal = service.propose(
        request, decision, workspace_id=WORKSPACE, now=NOW
    )
    with pytest.raises(ExecutionApprovalError, match="not bound to this exact exchange account"):
        service.approve_under_mandate(
            proposal.order_id,
            request,
            decision,
            mandate,
            authorization,
            workspace_id=WORKSPACE,
            account_connection_id="connection-other-002",
            now=NOW,
        )
    approved = service.approve_under_mandate(
        proposal.order_id,
        request,
        decision,
        mandate,
        authorization,
        workspace_id=WORKSPACE,
        account_connection_id="connection-test-001",
        now=NOW,
    )
    assert approved.state is ExecutionState.APPROVED
    assert approved.approval_actor_id == "human-owner-001"
    assert approved.account_connection_id == "connection-test-001"

    wrong_adapter = FakeBroker(account_connection_id="connection-other-002")
    wrong_adapter.account_credential_fingerprint = "a" * 64
    with pytest.raises(ExecutionApprovalError, match="adapter does not match"):
        service.submit(
            proposal.order_id, request, decision, wrong_adapter,
            workspace_id=WORKSPACE, now=NOW,
        )
    assert wrong_adapter.submissions == 0

    rotated_key_adapter = FakeBroker(account_connection_id="connection-test-001")
    rotated_key_adapter.account_credential_fingerprint = "b" * 64
    with pytest.raises(ExecutionApprovalError, match="adapter does not match"):
        service.submit(
            proposal.order_id, request, decision, rotated_key_adapter,
            workspace_id=WORKSPACE, now=NOW,
        )
    assert rotated_key_adapter.submissions == 0

    correct_adapter = FakeBroker(account_connection_id="connection-test-001")
    correct_adapter.account_credential_fingerprint = "a" * 64
    executed = service.submit(
        proposal.order_id, request, decision, correct_adapter,
        workspace_id=WORKSPACE, now=NOW,
    )
    assert executed.state is ExecutionState.SUBMITTED
    assert repository.verify_audit_chain(proposal.order_id, workspace_id=WORKSPACE)


def test_agent_cannot_use_rejected_or_mismatched_mandate_authorization(tmp_path):
    service, _ = _service(tmp_path)
    request = _request()
    decision = _decision(request)
    mandate = TradingMandate(
        mandate_id="mandate-agent-002",
        workspace_id=WORKSPACE,
        strategy_id="manual",
        strategy_version="0.1",
        instrument_ids=("BTC/USDT",),
        allowed_sides=(Side.BUY,),
        allowed_order_types=(OrderType.MARKET,),
        allowed_time_in_force=("GTC",),
        quote_currency="USDT",
        max_order_notional=Decimal("1000"),
        max_position_notional=Decimal("1500"),
        max_gross_exposure=Decimal("2000"),
        max_daily_loss=Decimal("100"),
        max_slippage_bps=Decimal("50"),
        max_orders_per_day=10,
        max_market_data_age_seconds=30,
        max_pretrade_age_seconds=60,
        valid_from=NOW - timedelta(minutes=1),
        expires_at=NOW + timedelta(days=1),
        approved_by="human-owner-001",
        approved_at=NOW - timedelta(seconds=1),
    )
    snapshot = MandateAccountSnapshot(
        quote_currency="USDT",
        current_price=Decimal("90000"),
        market_data_at=NOW,
        available_quote_balance=Decimal("2000"),
        current_position_notional=Decimal("0"),
        current_gross_exposure=Decimal("0"),
        daily_loss=Decimal("0"),
        orders_today=0,
    )
    authorization = authorize_mandated_order(
        mandate, request, decision, snapshot,
        workspace_id=WORKSPACE, now=NOW,
    )
    proposal = service.propose(
        request, decision, workspace_id=WORKSPACE, now=NOW
    )
    with pytest.raises(ExecutionApprovalError, match="not bound to this exact exchange account"):
        service.approve_under_mandate(
            proposal.order_id,
            request,
            decision,
            mandate,
            authorization,
            workspace_id=WORKSPACE,
            account_connection_id="connection-test-001",
            now=NOW,
        )
    with pytest.raises(ExecutionApprovalError, match="blocked this order"):
        service.approve_under_mandate(
            proposal.order_id,
            request,
            decision,
            mandate,
            replace(authorization, allowed=False, rejection_codes=("INSUFFICIENT_BALANCE",)),
            workspace_id=WORKSPACE,
            account_connection_id="connection-test-001",
            now=NOW,
        )


def test_execution_request_payload_round_trips_exact_decimal_order_terms():
    request = _request(quantity=Decimal("0.012500"))

    restored = ExecutionRequest.from_payload(request.to_payload())

    assert restored.to_payload() == request.to_payload()
    assert restored.intent.quantity == Decimal("0.012500")


def test_execution_request_payload_rejects_float_amounts_and_invalid_policy_flags():
    payload = _request().to_payload()
    payload["quantity"] = 0.01
    with pytest.raises(ValueError, match="decimal string"):
        ExecutionRequest.from_payload(payload)

    payload = _request().to_payload()
    payload["borrowed_funds"] = True
    with pytest.raises(ValueError, match="cash-funded"):
        ExecutionRequest.from_payload(payload)


def test_account_bound_proposal_persists_connection_and_credential_fingerprint(tmp_path):
    repository = SQLiteExecutionRepository(tmp_path / "account-bound-proposal.db")
    service = ExecutionService(repository)
    request = _request()
    decision = replace(
        _decision(request),
        account_evidence_snapshot_id="snapshot-42",
        account_evidence_snapshot_hash="b" * 64,
    )
    connection_id = "d3c39fc3-9873-4d1b-9a73-2fdcb19f8970"
    fingerprint = "c" * 64

    record = service.propose(
        request,
        decision,
        workspace_id=WORKSPACE,
        account_connection_id=connection_id,
        account_credential_fingerprint=fingerprint,
        now=NOW,
    )

    assert record.account_connection_id == connection_id
    assert record.account_credential_fingerprint == fingerprint
    approved = service.approve(
        record.order_id,
        workspace_id=WORKSPACE,
        fingerprint=record.fingerprint,
        actor_id="human-owner",
        account_connection_id=connection_id,
        account_credential_fingerprint=fingerprint,
        now=NOW + timedelta(seconds=1),
    )
    assert approved.account_connection_id == connection_id
    assert approved.account_credential_fingerprint == fingerprint
