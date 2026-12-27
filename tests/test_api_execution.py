from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from fastapi.testclient import TestClient

from atlas_quant.api.auth import AuthenticatedPrincipal
from atlas_quant.api.main import create_app
from atlas_quant.api.models import Base, StoredExecutionHalt, User, WorkspaceMembership, WorkspaceRole
from atlas_quant.api.settings import Settings
from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
    BrokerOrderReceipt,
    BrokerOrderStatus,
)
from atlas_quant.execution.postgres_repository import PostgreSQLExecutionRepository
from atlas_quant.api.workspaces import create_workspace


def build_app(tmp_path, *, members=()):
    database_path = tmp_path / "execution-api.sqlite3"
    app = create_app(Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
    ))
    Base.metadata.create_all(app.state.database_engine)

    with app.state.session_factory() as db:
        owner = User(email="owner@example.test", display_name="Owner")
        db.add(owner)
        db.flush()
        workspace = create_workspace(db, owner_user_id=owner.id, name="Execution workspace")
        users = {"owner": owner.id}
        for alias, role in members:
            member = User(email=f"{alias}@example.test", display_name=alias)
            db.add(member)
            db.flush()
            db.add(WorkspaceMembership(
                user_id=member.id,
                workspace_id=workspace.id,
                role=role.value,
            ))
            users[alias] = member.id
        db.commit()
        workspace_id = workspace.id

    @app.middleware("http")
    async def inject_test_identity(request, call_next):
        alias = request.headers.get("x-test-user")
        user_id = users.get(alias) if alias else None
        if user_id is not None:
            request.state.atlas_principal = AuthenticatedPrincipal(
                user_id=user_id,
                identity_provider="test",
                subject=f"subject-{alias}",
            )
        return await call_next(request)

    return app, workspace_id


def test_execution_status_halt_resume_and_order_monitor_are_workspace_scoped(tmp_path):
    app, workspace_id = build_app(tmp_path)
    base = f"/api/v1/workspaces/{workspace_id}/execution"

    with TestClient(app) as client:
        assert client.get(f"{base}/status").status_code == 401
        assert client.get(f"{base}/status", headers={"x-test-user": "owner"}).json() == {
            "halted": False,
            "reason": None,
            "actor_id": None,
            "updated_at": None,
        }
        assert client.get(
            f"{base}/orders",
            headers={"x-test-user": "owner"},
        ).json() == {"orders": []}

        halted = client.post(
            f"{base}/halt",
            headers={"x-test-user": "owner"},
            json={"reason": "Manual risk review"},
        )
        assert halted.status_code == 200, halted.text
        assert halted.json() == {"halted": True, "reason": "Manual risk review"}

        status = client.get(f"{base}/status", headers={"x-test-user": "owner"})
        assert status.status_code == 200
        assert status.json()["halted"] is True
        assert status.json()["reason"] == "Manual risk review"

        with app.state.session_factory() as db:
            halt = db.get(StoredExecutionHalt, workspace_id)
            assert halt is not None
            assert halt.halted is True
            assert halt.reason == "Manual risk review"
            assert halt.actor_id

        resumed = client.post(
            f"{base}/resume",
            headers={"x-test-user": "owner"},
            json={"reason": "Risk review completed"},
        )
        assert resumed.status_code == 200, resumed.text
        assert resumed.json() == {"halted": False, "reason": "Risk review completed"}
        assert client.get(
            f"{base}/status",
            headers={"x-test-user": "owner"},
        ).json()["halted"] is False


def test_execution_controls_require_workspace_admin(tmp_path):
    app, workspace_id = build_app(
        tmp_path,
        members=(("viewer", WorkspaceRole.VIEWER), ("researcher", WorkspaceRole.RESEARCHER)),
    )
    base = f"/api/v1/workspaces/{workspace_id}/execution"

    with TestClient(app) as client:
        for alias in ("viewer", "researcher"):
            assert client.get(
                f"{base}/status",
                headers={"x-test-user": alias},
            ).status_code == 403
            assert client.get(
                f"{base}/orders",
                headers={"x-test-user": alias},
            ).status_code == 403
            assert client.post(
                f"{base}/halt",
                headers={"x-test-user": alias},
                json={"reason": "Not authorised"},
            ).status_code == 403


def test_execution_order_not_found_does_not_cross_workspace(tmp_path):
    app, workspace_id = build_app(tmp_path)
    base = f"/api/v1/workspaces/{workspace_id}/execution"

    with TestClient(app) as client:
        missing = client.get(
            f"{base}/orders/not-a-real-order",
            headers={"x-test-user": "owner"},
        )
        assert missing.status_code == 404


def test_execution_fill_history_is_workspace_scoped_and_preserves_fees(tmp_path):
    app, workspace_id = build_app(
        tmp_path,
        members=(("viewer", WorkspaceRole.VIEWER),),
    )
    repository = PostgreSQLExecutionRepository(app.state.session_factory)
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    order_id = str(uuid4())
    client_order_id = "aq-0123456789abcdef0123456789"
    repository.create(
        order_id=order_id,
        workspace_id=str(workspace_id),
        intent_id="fill-api-intent",
        client_order_id=client_order_id,
        fingerprint="a" * 64,
        request_json='{"instrument_id":"BTC/USDT","side":"buy","quantity":"0.01"}',
        pretrade_json='{"allowed":true}',
        allowed=True,
        now=now,
    )
    repository.approve(
        order_id=order_id,
        workspace_id=str(workspace_id),
        fingerprint="a" * 64,
        actor_id="owner",
        actor_type="human",
        approved_at=now,
        expires_at=now + timedelta(minutes=5),
    )
    repository.begin_submit(order_id, workspace_id=str(workspace_id), now=now)
    receipt = BrokerOrderReceipt(
        client_order_id=client_order_id,
        venue_order_id="123",
        status=BrokerOrderStatus.PARTIALLY_FILLED,
        updated_at=now + timedelta(seconds=1),
        executed_quantity=Decimal("0.002"),
        average_price=Decimal("60000"),
    )
    repository.record_receipt(order_id, receipt, workspace_id=str(workspace_id))
    repository.record_fills(
        order_id,
        (
            BrokerFill(
                provider="binance_spot",
                provider_fill_id="api-fill-1",
                venue_order_id="123",
                client_order_id=client_order_id,
                instrument_id="BTC/USDT",
                side=Side.BUY,
                quantity=Decimal("0.002"),
                price=Decimal("60000"),
                fees=(BrokerFee(currency="BNB", amount=Decimal("0.00001")),),
                executed_at=now + timedelta(seconds=1),
            ),
        ),
        workspace_id=str(workspace_id),
    )
    base = f"/api/v1/workspaces/{workspace_id}/execution"
    with TestClient(app) as client:
        assert client.get(f"{base}/orders/{order_id}/fills").status_code == 401
        denied = client.get(
            f"{base}/orders/{order_id}/fills",
            headers={"x-test-user": "viewer"},
        )
        assert denied.status_code == 403
        response = client.get(
            f"{base}/orders/{order_id}/fills",
            headers={"x-test-user": "owner"},
        )
        assert response.status_code == 200, response.text
        result = response.json()["fills"]
        assert len(result) == 1
        assert result[0]["provider_fill_id"] == "api-fill-1"
        assert result[0]["fees"] == [{"currency": "BNB", "amount": "0.00001"}]
