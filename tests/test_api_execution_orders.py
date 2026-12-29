from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from atlas_quant.api.auth import AuthenticatedPrincipal
from atlas_quant.api.execution import _session_snapshot_hash
from atlas_quant.api.models import (
    Base,
    StoredExchangeAccountSnapshot,
    StoredExchangeConnection,
    StoredExecutionSession,
    User,
    WorkspaceMembership,
    WorkspaceRole,
)
from atlas_quant.api.main import create_app
from atlas_quant.api import execution_orders
from atlas_quant.api.settings import Settings
from atlas_quant.api.workspaces import create_workspace
from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
    BrokerOrderReceipt,
    BrokerOrderStatus,
)
from atlas_quant.paper.contracts import CashBalance, PortfolioSnapshot
from atlas_quant.paper.risk import MarketDataStatus, RiskContext


def build_app(tmp_path, *, with_viewer: bool = False):
    tmp_path.mkdir(parents=True, exist_ok=True)
    app = create_app(Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{(tmp_path / 'execution-orders.sqlite3').as_posix()}",
    ))
    Base.metadata.create_all(app.state.database_engine)

    with app.state.session_factory() as db:
        owner = User(email="owner@example.test", display_name="Owner")
        db.add(owner)
        db.flush()
        workspace = create_workspace(db, owner_user_id=owner.id, name="Order API test")
        users = {"owner": owner.id}
        if with_viewer:
            viewer = User(email="viewer@example.test", display_name="Viewer")
            db.add(viewer)
            db.flush()
            db.add(WorkspaceMembership(
                user_id=viewer.id,
                workspace_id=workspace.id,
                role=WorkspaceRole.VIEWER.value,
            ))
            users["viewer"] = viewer.id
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


def seed_testnet_session(app, workspace_id):
    now = datetime.now(UTC)
    connection_id = uuid4()
    fingerprint = "a" * 64
    assets = [
        {
            "asset": "USDT",
            "available": "1000",
            "locked": "0",
            "total": "1000",
        }
    ]
    payload = {
        "environment": "testnet",
        "account_scope": "Binance Spot Testnet",
        "assets": assets,
        "open_orders": [],
        "risk_valuation": {
            "status": "available",
            "total_equity": "1000",
            "quote_currency": "USDT",
        },
        "capture_kind": "execution_session_baseline",
        "spot_symbol_universe": [
            {"symbol": "BTCUSDT", "base_asset": "BTC", "quote_asset": "USDT"},
            {"symbol": "ETHUSDT", "base_asset": "ETH", "quote_asset": "USDT"},
        ],
        "allowed_instrument_ids": ["BTC/USDT"],
        "activity_scope": "atlas_allowed_spot_instruments",
    }
    with app.state.session_factory() as db:
        owner = db.query(User).filter(User.email == "owner@example.test").one()
        connection = StoredExchangeConnection(
            id=connection_id,
            workspace_id=workspace_id,
            created_by_user_id=owner.id,
            exchange="binance_spot",
            label="Binance Spot Testnet",
            api_key_hint="1234",
            credential_fingerprint=fingerprint,
            credential_ciphertext="encrypted-test-placeholder",
            credential_key_version=1,
            permission_summary={"environment": "testnet"},
            status="connected",
        )
        db.add(connection)
        db.flush()
        snapshot = StoredExchangeAccountSnapshot(
            workspace_id=workspace_id,
            connection_id=connection_id,
            exchange="binance_spot",
            captured_at=now,
            payload=payload,
            content_hash=_session_snapshot_hash(
                workspace_id,
                connection_id,
                "binance_spot",
                now,
                payload,
            ),
        )
        db.add(snapshot)
        db.flush()
        session = StoredExecutionSession(
            id=uuid4(),
            workspace_id=workspace_id,
            connection_id=connection_id,
            baseline_snapshot_id=snapshot.id,
            exchange="binance_spot",
            environment="testnet",
            credential_fingerprint=fingerprint,
            baseline_snapshot_hash=snapshot.content_hash,
            quote_currency="USDT",
            baseline_equity="1000",
            peak_equity="1000",
            started_at=now - timedelta(seconds=5),
            status="active",
            created_by_user_id=owner.id,
        )
        db.add(session)
        db.commit()
    return connection_id, fingerprint, now


class FakeRiskValuation:
    current_price = Decimal("50000")


class FakeBrokerAdapter:
    def __init__(self, connection_id: str, fingerprint: str, now: datetime):
        self.account_connection_id = connection_id
        self.account_credential_fingerprint = fingerprint
        self.now = now
        self.client_order_id = None
        self.request = None
        self.submitted = 0

    def submit_order(self, request, *, client_order_id):
        self.submitted += 1
        self.client_order_id = client_order_id
        self.request = request
        self.now = max(self.now, datetime.now(UTC))
        return BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="12345",
            status=BrokerOrderStatus.FILLED,
            updated_at=self.now,
            executed_quantity=request.intent.quantity,
            average_price=request.intent.reference_price,
        )

    def fetch_order(self, *, client_order_id, symbol):
        return BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="12345",
            status=BrokerOrderStatus.FILLED,
            updated_at=self.now,
            executed_quantity=self.request.intent.quantity,
            average_price=self.request.intent.reference_price,
        )

    def cancel_order(self, *, client_order_id, symbol):
        return BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="12345",
            status=BrokerOrderStatus.CANCELLED,
            updated_at=self.now,
        )

    def fetch_fills(self, *, client_order_id, venue_order_id, symbol):
        return (
            BrokerFill(
                provider="binance_spot",
                provider_fill_id="1",
                venue_order_id=venue_order_id,
                client_order_id=client_order_id,
                instrument_id=symbol,
                side=Side.BUY,
                quantity=self.request.intent.quantity,
                price=self.request.intent.reference_price,
                fees=(BrokerFee(currency="USDT", amount=Decimal("0.025")),),
                executed_at=self.now,
            ),
        )


def install_fake_execution_evidence(monkeypatch, *, now: datetime, connection_id, fingerprint):
    portfolio = PortfolioSnapshot(
        snapshot_id="risk-test-snapshot",
        captured_at=now,
        base_currency="USDT",
        cash_balances=(CashBalance(currency="USDT", settled_amount=Decimal("1000")),),
        positions=(),
        equity=Decimal("1000"),
        gross_exposure=Decimal("0"),
        realized_pnl=Decimal("0"),
        unrealized_pnl=Decimal("0"),
    )
    risk_context = RiskContext(
        portfolio=portfolio,
        now=now,
        market_data_status=MarketDataStatus.VALID,
        market_data_timestamp=now,
        session_start_equity=Decimal("1000"),
        peak_equity=Decimal("1000"),
        recent_order_times=(),
    )
    adapter = FakeBrokerAdapter(str(connection_id), fingerprint, now)
    monkeypatch.setattr(
        execution_orders,
        "_current_testnet_evidence",
        lambda **kwargs: (FakeRiskValuation(), risk_context, (), now),
    )
    monkeypatch.setattr(
        execution_orders,
        "build_binance_testnet_adapter",
        lambda *args, **kwargs: adapter,
    )
    return adapter


def test_submit_endpoint_requires_authenticated_admin_and_explicit_confirmation(tmp_path):
    app, workspace_id = build_app(tmp_path, with_viewer=True)
    connection_id = uuid4()
    path = f"/api/v1/workspaces/{workspace_id}/execution/orders/submit"
    body = {
        "connection_id": str(connection_id),
        "intent_id": "not-confirmed",
        "instrument_id": "BTC/USDT",
        "side": "buy",
        "quantity": "0.001",
        "confirm_testnet_order": False,
    }

    with TestClient(app) as client:
        assert client.post(path, json=body).status_code == 401
        viewer = client.post(path, headers={"x-test-user": "viewer"}, json={**body, "confirm_testnet_order": True})
        assert viewer.status_code == 403
        owner = client.post(path, headers={"x-test-user": "owner"}, json=body)
        assert owner.status_code == 422
        assert owner.json()["detail"]["code"] == "explicit_testnet_confirmation_required"


def test_submit_endpoint_rejects_client_supplied_risk_or_account_evidence(tmp_path):
    app, workspace_id = build_app(tmp_path)
    path = f"/api/v1/workspaces/{workspace_id}/execution/orders/submit"
    body = {
        "connection_id": str(uuid4()),
        "intent_id": "spoofed-risk-context",
        "instrument_id": "BTC/USDT",
        "side": "buy",
        "quantity": "0.001",
        "confirm_testnet_order": True,
        "risk_decision": {"allowed": True},
        "account_snapshot": {"equity": "1000000"},
    }

    with TestClient(app) as client:
        response = client.post(path, headers={"x-test-user": "owner"}, json=body)

    assert response.status_code == 422


def test_submit_endpoint_rejects_pairs_outside_the_session_scope(tmp_path, monkeypatch):
    app, workspace_id = build_app(tmp_path)
    connection_id, _fingerprint, _now = seed_testnet_session(app, workspace_id)
    monkeypatch.setattr(
        execution_orders,
        "_current_testnet_evidence",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("out-of-scope pair reached risk resolver")),
    )
    path = f"/api/v1/workspaces/{workspace_id}/execution/orders/submit"
    body = {
        "connection_id": str(connection_id),
        "intent_id": "out-of-scope-eth-order",
        "instrument_id": "ETH/USDT",
        "side": "buy",
        "quantity": "0.001",
        "order_type": "market",
        "confirm_testnet_order": True,
    }

    with TestClient(app) as client:
        response = client.post(path, headers={"x-test-user": "owner"}, json=body)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "session_instrument_scope_missing"


def test_submit_endpoint_persists_bound_order_and_reconciled_testnet_fill(tmp_path, monkeypatch):
    app, workspace_id = build_app(tmp_path)
    connection_id, fingerprint, now = seed_testnet_session(app, workspace_id)
    adapter = install_fake_execution_evidence(
        monkeypatch,
        now=now,
        connection_id=connection_id,
        fingerprint=fingerprint,
    )
    path = f"/api/v1/workspaces/{workspace_id}/execution/orders/submit"
    body = {
        "connection_id": str(connection_id),
        "intent_id": "testnet-order-001",
        "instrument_id": "BTC/USDT",
        "side": "buy",
        "quantity": "0.001",
        "order_type": "market",
        "confirm_testnet_order": True,
    }

    with TestClient(app) as client:
        response = client.post(path, headers={"x-test-user": "owner"}, json=body)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["submitted"] is True
    assert payload["outcome"] == "filled"
    assert payload["order"]["account_connection_id"] == str(connection_id)
    assert payload["order"]["state"] == "filled"
    assert adapter.submitted == 1

    with app.state.session_factory() as db:
        from atlas_quant.api.models import StoredExecutionFill, StoredExecutionOrder

        record = db.get(StoredExecutionOrder, payload["order"]["order_id"])
        assert record is not None
        assert record.account_connection_id == str(connection_id)
        assert record.account_credential_fingerprint == fingerprint
        fills = db.query(StoredExecutionFill).filter(
            StoredExecutionFill.order_id == record.order_id
        ).all()
        assert len(fills) == 1
        assert fills[0].fees == [{"currency": "USDT", "amount": "0.025"}]


def test_submit_endpoint_persists_blocked_risk_decision_without_submitting(tmp_path, monkeypatch):
    app, workspace_id = build_app(tmp_path)
    connection_id, fingerprint, now = seed_testnet_session(app, workspace_id)
    portfolio = PortfolioSnapshot(
        snapshot_id="empty-risk-snapshot",
        captured_at=now,
        base_currency="USDT",
        cash_balances=(CashBalance(currency="USDT", settled_amount=Decimal("1")),),
        positions=(),
        equity=Decimal("1"),
        gross_exposure=Decimal("0"),
        realized_pnl=Decimal("0"),
        unrealized_pnl=Decimal("0"),
    )
    risk_context = RiskContext(
        portfolio=portfolio,
        now=now,
        market_data_status=MarketDataStatus.VALID,
        market_data_timestamp=now,
        session_start_equity=Decimal("1"),
        peak_equity=Decimal("1"),
        recent_order_times=(),
    )
    adapter = FakeBrokerAdapter(str(connection_id), fingerprint, now)
    monkeypatch.setattr(
        execution_orders,
        "_current_testnet_evidence",
        lambda **kwargs: (FakeRiskValuation(), risk_context, (), now),
    )
    monkeypatch.setattr(
        execution_orders,
        "build_binance_testnet_adapter",
        lambda *args, **kwargs: adapter,
    )
    path = f"/api/v1/workspaces/{workspace_id}/execution/orders/submit"
    body = {
        "connection_id": str(connection_id),
        "intent_id": "testnet-order-risk-blocked",
        "instrument_id": "BTC/USDT",
        "side": "buy",
        "quantity": "0.001",
        "order_type": "market",
        "confirm_testnet_order": True,
    }

    with TestClient(app) as client:
        response = client.post(path, headers={"x-test-user": "owner"}, json=body)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["submitted"] is False
    assert payload["outcome"] == "blocked"
    assert payload["order"]["state"] == "blocked"
    assert adapter.submitted == 0


def test_session_ledger_reconciliation_rejects_unexplained_external_balance_change():
    class EmptyRepository:
        def list_orders(self, *, workspace_id, limit):
            return []

    class FakeService:
        repository = EmptyRepository()

    session = SimpleNamespace(started_at=datetime.now(UTC) - timedelta(minutes=1))
    baseline = {
        "assets": [
            {"asset": "USDT", "available": "1000", "locked": "0", "total": "1000"}
        ]
    }
    current_account = {
        "accountType": "SPOT",
        "canTrade": True,
        "permissions": ["SPOT"],
        "balances": [
            {"asset": "USDT", "free": "950", "locked": "0"}
        ],
    }

    with pytest.raises(Exception) as error:
        execution_orders._reconcile_session_ledger(
            baseline_payload=baseline,
            current_account=current_account,
            session=session,
            connection_id=uuid4(),
            service=FakeService(),
            workspace_id=uuid4(),
            now=datetime.now(UTC),
        )

    assert getattr(error.value, "status_code", None) == 409
    assert error.value.detail["code"] == "session_balance_reconciliation_failed"
