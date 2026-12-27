from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from atlas_quant.api.models import Base, User, Workspace
from atlas_quant.execution.contracts import BrokerOrderReceipt, BrokerOrderStatus, ExecutionState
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
        request_json='{"instrument_id":"BTC/USDT","quantity":"0.01"}',
        pretrade_json='{"allowed":true}',
        allowed=True,
        now=NOW,
    )


def test_postgres_repository_records_workspace_order_and_hash_chain(tmp_path):
    engine, factory, repository, workspace_id = make_repository(tmp_path)
    try:
        order = create_proposal(repository, workspace_id)
        assert order.state is ExecutionState.AWAITING_APPROVAL
        approved = repository.approve(
            order_id=order.order_id,
            workspace_id=workspace_id,
            fingerprint=order.fingerprint,
            actor_id="human-owner",
            actor_type="human",
            approved_at=NOW,
            expires_at=NOW.replace(minute=5),
        )
        assert approved.state is ExecutionState.APPROVED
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
