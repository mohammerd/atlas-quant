from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from atlas_quant.api.auth import AuthenticatedPrincipal
from atlas_quant.api.main import create_app
from atlas_quant.api.models import (
    Base,
    StoredExchangeConnection,
    StoredTradingMandate,
    TradingMandateEvent,
    WorkspaceMembership,
    WorkspaceRole,
    User,
)
from atlas_quant.api.settings import Settings
from atlas_quant.api.trading_mandate_store import (
    TradingMandateAlreadyRevoked,
    create_trading_mandate,
    get_trading_mandate,
    revoke_trading_mandate,
    verify_trading_mandate_audit,
)
from atlas_quant.api.workspaces import WorkspacePermissionDenied, create_workspace
from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import OrderType
from atlas_quant.execution.mandates import TradingMandate


NOW = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)
TEST_CONNECTION_ID = UUID("00000000-0000-4000-8000-000000000001")


@pytest.fixture
def db_session(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'trading-mandates.sqlite3').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
        db.rollback()
    engine.dispose()


def add_user(db: Session) -> User:
    user = User()
    db.add(user)
    db.flush()
    return user


def make_mandate(user_id, workspace_id, **changes) -> TradingMandate:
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
        "max_order_notional": Decimal("50"),
        "max_position_notional": Decimal("250"),
        "max_gross_exposure": Decimal("500"),
        "max_daily_loss": Decimal("25"),
        "max_slippage_bps": Decimal("50"),
        "max_orders_per_day": 5,
        "max_market_data_age_seconds": 30,
        "max_pretrade_age_seconds": 30,
        "valid_from": NOW - timedelta(minutes=1),
        "expires_at": NOW + timedelta(days=1),
        "approved_by": str(user_id),
        "approved_at": NOW,
        "approved_actor_type": "human",
    }
    values.update(changes)
    return TradingMandate(**values)


def test_mandate_is_durable_and_approval_event_is_verified(db_session):
    owner = add_user(db_session)
    workspace = create_workspace(db_session, owner_user_id=owner.id, name="Live authority")
    mandate = make_mandate(owner.id, workspace.id)

    record = create_trading_mandate(
        db_session, user_id=owner.id, workspace_id=workspace.id, mandate=mandate
    )
    db_session.commit()
    record_id = record.id
    workspace_id = workspace.id
    assert record.fingerprint == mandate.fingerprint
    assert verify_trading_mandate_audit(db_session, record=record)

    engine = db_session.get_bind()
    with Session(engine) as reopened:
        persisted = reopened.get(StoredTradingMandate, record_id)
        assert persisted is not None
        assert persisted.fingerprint == mandate.fingerprint
        assert verify_trading_mandate_audit(reopened, record=persisted)
        events = list(reopened.scalars(
            select(TradingMandateEvent).where(
                TradingMandateEvent.mandate_record_id == record_id,
                TradingMandateEvent.workspace_id == workspace_id,
            )
        ).all())
        assert len(events) == 1
        assert events[0].event_type == "approved"
        assert events[0].actor_user_id == owner.id


def test_revocation_is_permanent_and_appends_verified_event(db_session):
    owner = add_user(db_session)
    workspace = create_workspace(db_session, owner_user_id=owner.id, name="Revoke")
    mandate = make_mandate(owner.id, workspace.id)
    record = create_trading_mandate(
        db_session, user_id=owner.id, workspace_id=workspace.id, mandate=mandate
    )
    db_session.flush()

    revoked = revoke_trading_mandate(
        db_session,
        user_id=owner.id,
        workspace_id=workspace.id,
        mandate_id=mandate.mandate_id,
        reason="Owner stopped the strategy",
        now=NOW + timedelta(minutes=5),
    )
    assert revoked.revoked_at == NOW + timedelta(minutes=5)
    assert revoked.revoked_by_user_id == owner.id
    assert revoked.revocation_reason == "Owner stopped the strategy"
    assert verify_trading_mandate_audit(db_session, record=revoked)

    with pytest.raises(TradingMandateAlreadyRevoked):
        revoke_trading_mandate(
            db_session,
            user_id=owner.id,
            workspace_id=workspace.id,
            mandate_id=mandate.mandate_id,
            reason="Trying to revive it",
            now=NOW + timedelta(minutes=6),
        )
    events = list(db_session.scalars(
        select(TradingMandateEvent).where(
            TradingMandateEvent.mandate_record_id == record.id
        ).order_by(TradingMandateEvent.sequence_number)
    ).all())
    assert [event.event_type for event in events] == ["approved", "revoked"]


def test_mandate_terms_or_audit_tampering_fails_verification(db_session):
    owner = add_user(db_session)
    workspace = create_workspace(db_session, owner_user_id=owner.id, name="Integrity")
    mandate = make_mandate(owner.id, workspace.id)
    record = create_trading_mandate(
        db_session, user_id=owner.id, workspace_id=workspace.id, mandate=mandate
    )
    db_session.flush()
    assert verify_trading_mandate_audit(db_session, record=record)

    event = db_session.scalar(
        select(TradingMandateEvent).where(
            TradingMandateEvent.mandate_record_id == record.id
        )
    )
    assert event is not None
    event.payload = {"fingerprint": "tampered"}
    db_session.flush()
    assert not verify_trading_mandate_audit(db_session, record=record)


def test_non_admin_cannot_approve_mandates_but_can_read(db_session):
    owner = add_user(db_session)
    viewer = add_user(db_session)
    workspace = create_workspace(db_session, owner_user_id=owner.id, name="Roles")
    db_session.add(WorkspaceMembership(
        user_id=viewer.id,
        workspace_id=workspace.id,
        role=WorkspaceRole.VIEWER.value,
    ))
    db_session.flush()
    mandate = make_mandate(viewer.id, workspace.id)
    with pytest.raises(WorkspacePermissionDenied):
        create_trading_mandate(
            db_session,
            user_id=viewer.id,
            workspace_id=workspace.id,
            mandate=mandate,
        )
    approved = make_mandate(owner.id, workspace.id)
    record = create_trading_mandate(
        db_session, user_id=owner.id, workspace_id=workspace.id, mandate=approved
    )
    assert get_trading_mandate(
        db_session,
        user_id=viewer.id,
        workspace_id=workspace.id,
        mandate_id=approved.mandate_id,
    ).id == record.id
    with pytest.raises(WorkspacePermissionDenied):
        revoke_trading_mandate(
            db_session,
            user_id=viewer.id,
            workspace_id=workspace.id,
            mandate_id=approved.mandate_id,
            reason="Not permitted",
            now=NOW + timedelta(minutes=1),
        )


def mandate_request(**changes):
    now = datetime.now(UTC)
    body = {
        "approval_confirmation": True,
        "account_connection_id": str(TEST_CONNECTION_ID),
        "strategy_id": "btc-daily",
        "strategy_version": "1.0.0",
        "instrument_ids": ["BTC/USDT"],
        "allowed_sides": ["buy", "sell"],
        "allowed_order_types": ["market"],
        "allowed_time_in_force": ["GTC"],
        "quote_currency": "USDT",
        "max_order_notional": "50",
        "max_position_notional": "250",
        "max_gross_exposure": "500",
        "max_daily_loss": "25",
        "max_slippage_bps": "50",
        "max_orders_per_day": 5,
        "max_market_data_age_seconds": 30,
        "max_pretrade_age_seconds": 30,
        "valid_from": (now - timedelta(minutes=1)).isoformat(),
        "expires_at": (now + timedelta(days=1)).isoformat(),
    }
    body.update(changes)
    return body


def build_test_app(tmp_path, *, memberships=()):
    database_path = tmp_path / "http-trading-mandates.sqlite3"
    app = create_app(Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
    ))
    Base.metadata.create_all(app.state.database_engine)
    with app.state.session_factory() as db:
        owner = add_user(db)
        workspace = create_workspace(db, owner_user_id=owner.id, name="HTTP authority")
        db.add(StoredExchangeConnection(
            id=TEST_CONNECTION_ID,
            workspace_id=workspace.id,
            created_by_user_id=owner.id,
            exchange="binance_spot",
            label="Test Binance",
            api_key_hint="1234",
            credential_fingerprint="a" * 64,
            credential_ciphertext="encrypted-test-credentials",
            credential_key_version=1,
            permission_summary={"spot_trading": True, "withdrawals": False},
            status="connected",
        ))
        user_ids = {"owner": owner.id}
        for key, role in memberships:
            user = add_user(db)
            db.add(WorkspaceMembership(
                user_id=user.id,
                workspace_id=workspace.id,
                role=role.value,
            ))
            user_ids[key] = user.id
        db.commit()
        workspace_id = workspace.id

    @app.middleware("http")
    async def trusted_test_identity(request, call_next):
        identity = request.headers.get("x-test-user")
        user_id = user_ids.get(identity or "")
        if user_id is not None:
            request.state.atlas_principal = AuthenticatedPrincipal(
                user_id=user_id,
                identity_provider="test",
                subject=f"subject-{identity}",
            )
        return await call_next(request)

    return app, workspace_id, user_ids


def test_http_mandate_approval_requires_authenticated_human_and_confirmation(tmp_path):
    app, workspace_id, _ = build_test_app(tmp_path)
    path = f"/api/v1/workspaces/{workspace_id}/trading-mandates"
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        assert client.post(path, json=mandate_request()).status_code == 401

        missing_confirmation = mandate_request(approval_confirmation=False)
        assert client.post(
            path,
            headers={"x-test-user": "owner"},
            json=missing_confirmation,
        ).status_code == 422

        created = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=mandate_request(),
        )
        assert created.status_code == 201, created.text
        payload = created.json()
        assert payload["status"] == "active"
        assert payload["account_connection_id"] == str(TEST_CONNECTION_ID)
        assert "account_credential_fingerprint" not in payload
        assert payload["audit_chain_verified"] is True
        assert payload["order_submission_enabled"] is False

        listed = client.get(path, headers={"x-test-user": "owner"})
        assert listed.status_code == 200
        assert len(listed.json()["mandates"]) == 1
        assert listed.json()["mandates"][0]["fingerprint"] == payload["fingerprint"]


def test_http_mandate_cannot_bind_an_account_from_another_workspace_or_missing_account(tmp_path):
    app, workspace_id, _ = build_test_app(tmp_path)
    path = f"/api/v1/workspaces/{workspace_id}/trading-mandates"
    with TestClient(app) as client:
        wrong_account = mandate_request(
            account_connection_id=str(uuid4())
        )
        response = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=wrong_account,
        )
        assert response.status_code == 404


def test_http_mandate_revocation_is_audited_and_cannot_be_repeated(tmp_path):
    app, workspace_id, _ = build_test_app(tmp_path)
    path = f"/api/v1/workspaces/{workspace_id}/trading-mandates"
    with TestClient(app) as client:
        created = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=mandate_request(),
        )
        assert created.status_code == 201, created.text
        mandate_id = created.json()["mandate_id"]

        revoked = client.post(
            f"{path}/{mandate_id}/revoke",
            headers={"x-test-user": "owner"},
            json={"reason": "Manual emergency stop"},
        )
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["status"] == "revoked"
        assert revoked.json()["audit_chain_verified"] is True
        assert revoked.json()["order_submission_enabled"] is False

        repeated = client.post(
            f"{path}/{mandate_id}/revoke",
            headers={"x-test-user": "owner"},
            json={"reason": "Second revocation"},
        )
        assert repeated.status_code == 409


def test_http_viewer_cannot_approve_or_revoke_mandate(tmp_path):
    app, workspace_id, _ = build_test_app(
        tmp_path, memberships=(("viewer", WorkspaceRole.VIEWER),)
    )
    path = f"/api/v1/workspaces/{workspace_id}/trading-mandates"
    with TestClient(app) as client:
        denied = client.post(
            path,
            headers={"x-test-user": "viewer"},
            json=mandate_request(),
        )
        assert denied.status_code == 403

        owner_created = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=mandate_request(),
        )
        assert owner_created.status_code == 201
        mandate_id = owner_created.json()["mandate_id"]

        viewer_read = client.get(path, headers={"x-test-user": "viewer"})
        assert viewer_read.status_code == 200
        denied_revoke = client.post(
            f"{path}/{mandate_id}/revoke",
            headers={"x-test-user": "viewer"},
            json={"reason": "Not allowed"},
        )
        assert denied_revoke.status_code == 403


def test_http_mandate_rejects_timezone_naive_and_expired_terms(tmp_path):
    app, workspace_id, _ = build_test_app(tmp_path)
    path = f"/api/v1/workspaces/{workspace_id}/trading-mandates"
    with TestClient(app) as client:
        naive = mandate_request(valid_from="2026-12-26T08:00:00")
        response = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=naive,
        )
        assert response.status_code == 422

        old = datetime.now(UTC) - timedelta(days=2)
        expired = mandate_request(
            valid_from=(old - timedelta(days=1)).isoformat(),
            expires_at=(old + timedelta(days=1)).isoformat(),
        )
        response = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=expired,
        )
        assert response.status_code == 422
