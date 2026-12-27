from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from atlas_quant.api.mandate_authorization import authorize_persisted_mandate
from atlas_quant.api.models import (
    Base,
    StoredExchangeConnection,
    TradingMandateEvent,
    User,
    WorkspaceMembership,
    WorkspaceRole,
)
from atlas_quant.api.trading_mandate_store import (
    TradingMandateIntegrityError,
    create_trading_mandate,
    revoke_trading_mandate,
)
from atlas_quant.api.workspaces import (
    WorkspacePermissionDenied,
    create_workspace,
)
from atlas_quant.compliance.policy import (
    ComplianceDecision,
    Side,
    TransactionKind,
)
from atlas_quant.execution.contracts import ExecutionRequest, OrderType
from atlas_quant.execution.mandates import MandateAccountSnapshot, TradingMandate
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import OrderIntent, RiskDecision, RiskOutcome, TradeProposal
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint


NOW = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)
TEST_CONNECTION_ID = UUID("00000000-0000-4000-8000-000000000002")


@pytest.fixture
def db_session(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'mandate-authorization.sqlite3').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
        db.rollback()
    engine.dispose()


def create_owner_workspace(db: Session):
    owner = User()
    db.add(owner)
    db.flush()
    workspace = create_workspace(db, owner_user_id=owner.id, name="Execution authority")
    db.flush()
    return owner, workspace


def make_mandate(owner_id, workspace_id, **changes) -> TradingMandate:
    values = {
        "mandate_id": uuid4().hex,
        "workspace_id": str(workspace_id),
        "strategy_id": "btc-daily",
        "strategy_version": "1.0.0",
        "instrument_ids": ("BTC/USDT",),
        "allowed_sides": (Side.BUY, Side.SELL),
        "allowed_order_types": (OrderType.MARKET,),
        "allowed_time_in_force": ("GTC",),
        "quote_currency": "USDT",
        "max_order_notional": Decimal("500"),
        "max_position_notional": Decimal("1000"),
        "max_gross_exposure": Decimal("1500"),
        "max_daily_loss": Decimal("100"),
        "max_slippage_bps": Decimal("100"),
        "max_orders_per_day": 10,
        "max_market_data_age_seconds": 30,
        "max_pretrade_age_seconds": 60,
        "valid_from": NOW - timedelta(minutes=1),
        "expires_at": NOW + timedelta(days=1),
        "approved_by": str(owner_id),
        "approved_at": NOW,
        "approved_actor_type": "human",
    }
    values.update(changes)
    return TradingMandate(**values)


def make_request(*, quantity=Decimal("2"), reference_price=Decimal("100")) -> ExecutionRequest:
    intent = OrderIntent(
        intent_id=f"intent-{uuid4().hex}",
        proposal=TradeProposal(
            instrument_id="BTC/USDT",
            asset_class=AssetClass.CRYPTO,
            side=Side.BUY,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
        ),
        quantity=quantity,
        quote_currency="USDT",
        strategy_id="btc-daily",
        strategy_version="1.0.0",
        proposed_at=NOW,
        reference_price=reference_price,
        signal_id=f"signal-{uuid4().hex}",
    )
    return ExecutionRequest(intent, order_type=OrderType.MARKET)


def make_pretrade(request: ExecutionRequest, *, evaluated_at=NOW) -> PreTradeDecision:
    intent = request.intent
    compliance = ComplianceDecision(
        policy_checks_passed=True,
        code="approved",
        explanation="Test-only deterministic compliance decision.",
        policy_version="test-v1",
        review_required=False,
    )
    risk = RiskDecision(
        decision_id=f"risk-{uuid4().hex}",
        intent_id=intent.intent_id,
        outcome=RiskOutcome.APPROVED,
        evaluated_at=evaluated_at,
        policy_version="test-v1",
        applied_rules=("cash-available",),
        rejection_codes=(),
        explanation="Test-only deterministic risk decision.",
    )
    return PreTradeDecision(
        decision_id=f"pretrade-{uuid4().hex}",
        intent_id=intent.intent_id,
        evaluated_at=evaluated_at,
        compliance_decision=compliance,
        risk_decision=risk,
        review=None,
        allowed=True,
        intent_fingerprint=order_intent_fingerprint(intent),
    )


def make_snapshot(*, market_data_at=NOW - timedelta(seconds=5)) -> MandateAccountSnapshot:
    return MandateAccountSnapshot(
        quote_currency="USDT",
        current_price=Decimal("100"),
        market_data_at=market_data_at,
        available_quote_balance=Decimal("1000"),
        current_position_notional=Decimal("100"),
        current_gross_exposure=Decimal("200"),
        daily_loss=Decimal("10"),
        orders_today=1,
        account_connection_id=str(TEST_CONNECTION_ID),
        account_credential_fingerprint="b" * 64,
    )


def persist_mandate(db, owner, workspace, **changes):
    connection = StoredExchangeConnection(
        id=TEST_CONNECTION_ID,
        workspace_id=workspace.id,
        created_by_user_id=owner.id,
        exchange="binance_spot",
        label="Test Binance",
        api_key_hint="1234",
        credential_fingerprint="b" * 64,
        credential_ciphertext="encrypted-test-credentials",
        credential_key_version=1,
        permission_summary={"spot_trading": True, "withdrawals": False},
        status="connected",
    )
    db.add(connection)
    db.flush()
    mandate = make_mandate(
        owner.id,
        workspace.id,
        account_connection_id=str(TEST_CONNECTION_ID),
        account_credential_fingerprint="b" * 64,
        **changes,
    )
    record = create_trading_mandate(
        db,
        user_id=owner.id,
        workspace_id=workspace.id,
        mandate=mandate,
    )
    db.flush()
    return mandate, record


def test_persisted_mandate_authorizes_order_only_after_audit_verification(db_session):
    owner, workspace = create_owner_workspace(db_session)
    mandate, _ = persist_mandate(db_session, owner, workspace)
    request = make_request()
    decision = authorize_persisted_mandate(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        mandate_id=mandate.mandate_id,
        account_connection_id=TEST_CONNECTION_ID,
        request=request,
        pretrade=make_pretrade(request),
        snapshot=make_snapshot(),
        now=NOW,
    )

    assert decision.allowed is True
    assert decision.rejection_codes == ()
    assert decision.mandate_id == mandate.mandate_id
    assert decision.mandate_fingerprint == mandate.fingerprint
    assert decision.order_notional == Decimal("200")
    assert decision.account_connection_id == str(TEST_CONNECTION_ID)
    with pytest.raises(TradingMandateIntegrityError, match="not bound to this exact exchange account"):
        authorize_persisted_mandate(
            db_session,
            user_id=owner.id,
            workspace_id=workspace.id,
            mandate_id=mandate.mandate_id,
            account_connection_id=uuid4(),
            request=request,
            pretrade=make_pretrade(request),
            snapshot=make_snapshot(),
            now=NOW,
        )
    # This bridge returns a decision only; it never submits an order.
    assert not hasattr(decision, "venue_order_id")



def test_persisted_mandate_rejects_disconnected_account(db_session):
    owner, workspace = create_owner_workspace(db_session)
    mandate, _ = persist_mandate(db_session, owner, workspace)
    connection = db_session.get(StoredExchangeConnection, TEST_CONNECTION_ID)
    assert connection is not None
    connection.status = "revoked"
    connection.revoked_at = NOW + timedelta(seconds=1)
    connection.credential_ciphertext = None
    db_session.flush()
    request = make_request()

    with pytest.raises(TradingMandateIntegrityError, match="no longer active"):
        authorize_persisted_mandate(
            db_session,
            user_id=owner.id,
            workspace_id=workspace.id,
            mandate_id=mandate.mandate_id,
            account_connection_id=TEST_CONNECTION_ID,
            request=request,
            pretrade=make_pretrade(request),
            snapshot=make_snapshot(),
            now=NOW + timedelta(seconds=2),
        )


def test_persisted_mandate_rejects_changed_credentials(db_session):
    owner, workspace = create_owner_workspace(db_session)
    mandate, _ = persist_mandate(db_session, owner, workspace)
    connection = db_session.get(StoredExchangeConnection, TEST_CONNECTION_ID)
    assert connection is not None
    connection.credential_fingerprint = "c" * 64
    db_session.flush()
    request = make_request()

    with pytest.raises(TradingMandateIntegrityError, match="credentials changed"):
        authorize_persisted_mandate(
            db_session,
            user_id=owner.id,
            workspace_id=workspace.id,
            mandate_id=mandate.mandate_id,
            account_connection_id=TEST_CONNECTION_ID,
            request=request,
            pretrade=make_pretrade(request),
            snapshot=make_snapshot(),
            now=NOW,
        )


def test_persisted_mandate_rejects_account_snapshot_from_another_connection(db_session):
    owner, workspace = create_owner_workspace(db_session)
    mandate, _ = persist_mandate(db_session, owner, workspace)
    request = make_request()
    snapshot = replace(make_snapshot(), account_connection_id=str(uuid4()))
    decision = authorize_persisted_mandate(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        mandate_id=mandate.mandate_id,
        account_connection_id=TEST_CONNECTION_ID,
        request=request,
        pretrade=make_pretrade(request),
        snapshot=snapshot,
        now=NOW,
    )
    assert decision.allowed is False
    assert "ACCOUNT_SNAPSHOT_CONNECTION_MISMATCH" in decision.rejection_codes


def test_revoked_persisted_mandate_blocks_new_authorization(db_session):
    owner, workspace = create_owner_workspace(db_session)
    mandate, _ = persist_mandate(db_session, owner, workspace)
    revoke_trading_mandate(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        mandate_id=mandate.mandate_id,
        reason="Owner halted the strategy",
        now=NOW + timedelta(seconds=1),
    )
    request = make_request()

    decision = authorize_persisted_mandate(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        mandate_id=mandate.mandate_id,
        account_connection_id=TEST_CONNECTION_ID,
        request=request,
        pretrade=make_pretrade(request),
        snapshot=make_snapshot(),
        now=NOW + timedelta(seconds=2),
    )

    assert decision.allowed is False
    assert "MANDATE_REVOKED" in decision.rejection_codes


def test_expired_persisted_mandate_blocks_new_authorization(db_session):
    owner, workspace = create_owner_workspace(db_session)
    mandate, _ = persist_mandate(db_session, owner, workspace)
    request = make_request()

    decision = authorize_persisted_mandate(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        mandate_id=mandate.mandate_id,
        account_connection_id=TEST_CONNECTION_ID,
        request=request,
        pretrade=make_pretrade(request),
        snapshot=make_snapshot(),
        now=NOW + timedelta(days=2),
    )

    assert decision.allowed is False
    assert "MANDATE_OUTSIDE_VALIDITY" in decision.rejection_codes


def test_corrupted_mandate_audit_is_rejected_before_policy_evaluation(db_session):
    owner, workspace = create_owner_workspace(db_session)
    mandate, record = persist_mandate(db_session, owner, workspace)
    event = db_session.scalar(
        select(TradingMandateEvent).where(
            TradingMandateEvent.mandate_record_id == record.id
        )
    )
    assert event is not None
    event.payload = {"mandate_id": "tampered"}
    db_session.flush()
    request = make_request()

    with pytest.raises(TradingMandateIntegrityError, match="failed verification"):
        authorize_persisted_mandate(
            db_session,
            user_id=owner.id,
            workspace_id=workspace.id,
            mandate_id=mandate.mandate_id,
            account_connection_id=TEST_CONNECTION_ID,
            request=request,
            pretrade=make_pretrade(request),
            snapshot=make_snapshot(),
            now=NOW,
        )


def test_non_admin_workspace_member_cannot_use_persisted_mandate_bridge(db_session):
    owner, workspace = create_owner_workspace(db_session)
    mandate, _ = persist_mandate(db_session, owner, workspace)
    viewer = User()
    db_session.add(viewer)
    db_session.flush()
    db_session.add(WorkspaceMembership(
        user_id=viewer.id,
        workspace_id=workspace.id,
        role=WorkspaceRole.VIEWER.value,
    ))
    db_session.flush()
    request = make_request()

    with pytest.raises(WorkspacePermissionDenied):
        authorize_persisted_mandate(
            db_session,
            user_id=viewer.id,
            workspace_id=workspace.id,
            mandate_id=mandate.mandate_id,
            account_connection_id=TEST_CONNECTION_ID,
            request=request,
            pretrade=make_pretrade(request),
            snapshot=make_snapshot(),
            now=NOW,
        )


def test_persisted_mandate_bridge_applies_exact_strategy_and_notional_limits(db_session):
    owner, workspace = create_owner_workspace(db_session)
    mandate, _ = persist_mandate(
        db_session,
        owner,
        workspace,
        max_order_notional=Decimal("100"),
    )
    request = make_request(quantity=Decimal("2"))
    decision = authorize_persisted_mandate(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        mandate_id=mandate.mandate_id,
        account_connection_id=TEST_CONNECTION_ID,
        request=request,
        pretrade=make_pretrade(request),
        snapshot=make_snapshot(),
        now=NOW,
    )

    assert decision.allowed is False
    assert "MAX_ORDER_NOTIONAL_EXCEEDED" in decision.rejection_codes
