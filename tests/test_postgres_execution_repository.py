from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from atlas_quant.api.models import Base, StoredExchangeConnection, User, Workspace
from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
    BrokerOrderReceipt,
    BrokerOrderStatus,
    ExecutionState,
)
from atlas_quant.execution.postgres_repository import PostgreSQLExecutionRepository


NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


def make_repository(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'execution-ledger.sqlite').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    with factory.begin() as db:
        user = User(email="exec@example.test")
        db.add(user)
        db.flush()
        workspace = Workspace(name="Execution tests", created_by_user_id=user.id)
        db.add(workspace)
        db.flush()
        workspace_id = workspace.id
    return engine, factory, PostgreSQLExecutionRepository(factory), str(workspace_id)


def create_proposal(repository, workspace_id):
    return repository.create(
        order_id=str(uuid4()),
        workspace_id=workspace_id,
        intent_id="intent-001",
        client_order_id="aq-0123456789abcdef0123456789",
        fingerprint="a" * 64,
        request_json='{"instrument_id":"BTC/USDT","quantity":"0.01","side":"buy"}',
        pretrade_json='{"allowed":true}',
        allowed=True,
        now=NOW,
    )


def test_postgres_repository_records_workspace_order_and_hash_chain(tmp_path):
    engine, factory, repository, workspace_id = make_repository(tmp_path)
    try:
        order = create_proposal(repository, workspace_id)
        assert order.state is ExecutionState.AWAITING_APPROVAL
        with factory.begin() as db:
            user = db.query(User).first()
            connection = StoredExchangeConnection(
                workspace_id=UUID(workspace_id),
                created_by_user_id=user.id,
                exchange="binance_spot",
                label="Execution account",
                api_key_hint="1234",
                credential_fingerprint="c" * 64,
                credential_ciphertext="test-ciphertext",
                credential_key_version=1,
                permission_summary={"spot_trading": True},
                status="connected",
            )
            db.add(connection)
            db.flush()
            connection_id = str(connection.id)
        approved = repository.approve(
            order_id=order.order_id,
            workspace_id=workspace_id,
            fingerprint=order.fingerprint,
            actor_id="human-owner",
            actor_type="mandate",
            approved_at=NOW,
            expires_at=NOW.replace(minute=5),
            account_connection_id=connection_id,
            account_credential_fingerprint="c" * 64,
        )
        assert approved.state is ExecutionState.APPROVED
        assert approved.account_connection_id == connection_id
        assert approved.account_credential_fingerprint == "c" * 64
        assert approved.account_connection_id == connection_id
        submitting = repository.begin_submit(order.order_id, workspace_id=workspace_id, now=NOW)
        assert submitting.state is ExecutionState.SUBMITTING
        receipt = BrokerOrderReceipt(
            client_order_id=order.client_order_id,
            venue_order_id="venue-123",
            status=BrokerOrderStatus.OPEN,
            updated_at=NOW,
        )
        submitted = repository.record_receipt(order.order_id, receipt, workspace_id=workspace_id)
        assert submitted.state is ExecutionState.SUBMITTED
        assert repository.verify_audit_chain(order.order_id, workspace_id=workspace_id)
        assert repository.list_orders(workspace_id=workspace_id)[0].order_id == order.order_id
    finally:
        engine.dispose()


def test_postgres_repository_halt_is_persistent_and_workspace_scoped(tmp_path):
    engine, factory, repository, workspace_id = make_repository(tmp_path)
    try:
        repository.set_halted(
            workspace_id,
            halted=True,
            reason="manual emergency stop",
            actor_id="human-owner",
            now=NOW,
        )
        assert repository.is_halted(workspace_id)
        assert repository.verify_halt_history(workspace_id)
        with factory.begin() as db:
            other = Workspace(
                name="Other workspace",
                created_by_user_id=db.query(User).first().id,
            )
            db.add(other)
            db.flush()
            other_id = str(other.id)
        assert not repository.is_halted(other_id)
    finally:
        engine.dispose()


def test_postgres_repository_rejects_duplicate_intent_with_changed_fingerprint(tmp_path):
    from atlas_quant.execution.repository import ExecutionIntegrityError

    engine, factory, repository, workspace_id = make_repository(tmp_path)
    try:
        create_proposal(repository, workspace_id)
        try:
            repository.create(
                order_id=str(uuid4()),
                workspace_id=workspace_id,
                intent_id="intent-001",
                client_order_id="aq-abcdef0123456789abcdef012345",
                fingerprint="b" * 64,
                request_json='{"instrument_id":"BTC/USDT","quantity":"0.02"}',
                pretrade_json='{"allowed":true}',
                allowed=True,
                now=NOW,
            )
        except ExecutionIntegrityError:
            pass
        else:
            raise AssertionError("expected immutable intent fingerprint enforcement")
    finally:
        engine.dispose()



def test_postgres_repository_persists_and_deduplicates_provider_fills(tmp_path):
    from atlas_quant.execution.repository import ExecutionIntegrityError

    engine, factory, repository, workspace_id = make_repository(tmp_path)
    try:
        order = create_proposal(repository, workspace_id)
        repository.approve(
            order_id=order.order_id,
            workspace_id=workspace_id,
            fingerprint=order.fingerprint,
            actor_id="human-owner",
            actor_type="human",
            approved_at=NOW,
            expires_at=NOW.replace(minute=5),
        )
        repository.begin_submit(order.order_id, workspace_id=workspace_id, now=NOW)
        receipt = BrokerOrderReceipt(
            client_order_id=order.client_order_id,
            venue_order_id="venue-123",
            status=BrokerOrderStatus.PARTIALLY_FILLED,
            updated_at=NOW + timedelta(seconds=1),
            executed_quantity=Decimal("0.004"),
            average_price=Decimal("60000"),
        )
        repository.record_receipt(order.order_id, receipt, workspace_id=workspace_id)
        fills = (
            BrokerFill(
                provider="binance_spot",
                provider_fill_id="trade-1",
                venue_order_id="venue-123",
                client_order_id=order.client_order_id,
                instrument_id="BTC/USDT",
                side=Side.BUY,
                quantity=Decimal("0.002"),
                price=Decimal("59990"),
                fees=(BrokerFee(currency="BNB", amount=Decimal("0.00001")),),
                executed_at=NOW + timedelta(seconds=1),
            ),
            BrokerFill(
                provider="binance_spot",
                provider_fill_id="trade-2",
                venue_order_id="venue-123",
                client_order_id=order.client_order_id,
                instrument_id="BTC/USDT",
                side=Side.BUY,
                quantity=Decimal("0.002"),
                price=Decimal("60010"),
                fees=(BrokerFee(currency="USDT", amount=Decimal("0.01")),),
                executed_at=NOW + timedelta(seconds=2),
            ),
        )
        assert repository.record_fills(order.order_id, fills, workspace_id=workspace_id) == 2
        assert repository.record_fills(order.order_id, fills, workspace_id=workspace_id) == 0
        stored = repository.list_fills(order.order_id, workspace_id=workspace_id)
        assert len(stored) == 2
        assert sum((fill.quantity for fill in stored), Decimal("0")) == Decimal("0.004")
        assert stored[0].fees[0].currency == "BNB"
        assert stored[1].fees[0].currency == "USDT"
        assert repository.verify_audit_chain(order.order_id, workspace_id=workspace_id)

        changed = (
            replace(
                fills[0],
                fees=(BrokerFee(currency="BNB", amount=Decimal("0.00002")),),
            ),
        )
        try:
            repository.record_fills(order.order_id, changed, workspace_id=workspace_id)
        except ExecutionIntegrityError:
            pass
        else:
            raise AssertionError("expected provider fill identity conflict")
    finally:
        engine.dispose()
