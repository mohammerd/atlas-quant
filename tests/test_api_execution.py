from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from atlas_quant.api import execution as execution_api
from atlas_quant.api.auth import AuthenticatedPrincipal
from atlas_quant.api.exchange_connections import ExchangeClients
from atlas_quant.api.main import create_app
from atlas_quant.api.models import (
    Base,
    StoredExchangeAccountSnapshot,
    StoredExchangeConnection,
    StoredExecutionHalt,
    StoredExecutionOrder,
    StoredExecutionSession,
    User,
    WorkspaceMembership,
    WorkspaceRole,
)
from atlas_quant.compliance.policy import ComplianceDecision, TradeProposal, TransactionKind
from atlas_quant.execution.contracts import ExecutionRequest, OrderType
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import OrderIntent, RiskDecision, RiskOutcome
from atlas_quant.paper.pretrade import PreTradeDecision, order_intent_fingerprint
from atlas_quant.api.settings import Settings
from atlas_quant.compliance.policy import Side
from atlas_quant.execution.binance_readonly import BinanceSpotClient
from atlas_quant.execution.contracts import (
    BrokerFee,
    BrokerFill,
    BrokerOrderReceipt,
    BrokerOrderStatus,
)
from atlas_quant.execution.postgres_repository import PostgreSQLExecutionRepository
from atlas_quant.api.workspaces import create_workspace




def seed_active_testnet_session(app, workspace_id):
    connection_id = seed_session_connection(app, workspace_id)
    now = datetime.now(UTC)
    with app.state.session_factory() as db:
        owner = db.query(User).filter(User.email == "owner@example.test").one()
        snapshot_id = uuid4()
        payload = {
            "environment": "testnet",
            "account_scope": "Binance Spot Testnet",
            "assets": [
                {"asset": "USDT", "available_quantity": "1000", "locked_quantity": "0"}
            ],
            "open_orders": [],
            "spot_symbol_universe": [
                {"symbol": "BTCUSDT", "base_asset": "BTC", "quote_asset": "USDT"}
            ],
        }
        snapshot = StoredExchangeAccountSnapshot(
            id=snapshot_id,
            workspace_id=workspace_id,
            connection_id=connection_id,
            exchange="binance_spot",
            captured_at=now,
            payload=payload,
            content_hash="b" * 64,
        )
        db.add(snapshot)
        session = StoredExecutionSession(
            id=uuid4(),
            workspace_id=workspace_id,
            connection_id=connection_id,
            baseline_snapshot_id=snapshot_id,
            exchange="binance_spot",
            environment="testnet",
            credential_fingerprint="a" * 64,
            baseline_snapshot_hash="b" * 64,
            quote_currency="USDT",
            baseline_equity="1000",
            peak_equity="1000",
            started_at=now,
            status="active",
            created_by_user_id=owner.id,
        )
        db.add(session)
        db.commit()
        return connection_id, session.id


def _approved_order_context(db, *, workspace_id, body, now):
    connection = db.get(StoredExchangeConnection, body.connection_id)
    session = db.query(StoredExecutionSession).filter(
        StoredExecutionSession.workspace_id == workspace_id,
        StoredExecutionSession.connection_id == body.connection_id,
        StoredExecutionSession.status == "active",
    ).one()
    side = Side(body.side)
    intent = OrderIntent(
        intent_id=str(body.intent_id),
        proposal=TradeProposal(
            instrument_id=body.instrument_id,
            asset_class=AssetClass.CRYPTO,
            side=side,
            transaction_kind=TransactionKind.SPOT,
            cash_funded=True,
            ownership_confirmed=side is Side.SELL,
            possession_confirmed=True,
        ),
        quantity=body.quantity,
        quote_currency="USDT",
        strategy_id="manual",
        strategy_version="test-v1",
        proposed_at=now,
        reference_price=Decimal("50000"),
    )
    execution_request = ExecutionRequest(
        intent=intent,
        order_type=OrderType(body.order_type),
        limit_price=body.limit_price,
        time_in_force=body.time_in_force,
    )
    compliance = ComplianceDecision(
        policy_checks_passed=True,
        code="policy_checks_passed",
        explanation="test policy approval",
        policy_version="0.2.0",
        review_required=False,
    )
    risk = RiskDecision(
        decision_id=f"risk-{uuid4().hex}",
        intent_id=intent.intent_id,
        outcome=RiskOutcome.APPROVED,
        evaluated_at=now,
        policy_version="risk-v1",
        applied_rules=("manual_halt", "market_data_quality"),
        rejection_codes=(),
        explanation="test risk approval",
    )
    decision = PreTradeDecision(
        decision_id=f"decision-{uuid4().hex}",
        intent_id=intent.intent_id,
        evaluated_at=now,
        compliance_decision=compliance,
        risk_decision=risk,
        review=None,
        allowed=True,
        intent_fingerprint=order_intent_fingerprint(intent),
    )
    return execution_request, decision, session, connection, {
        "environment": "testnet",
        "account_equity": "1000",
        "daily_loss_scope": "session_start_equity_only",
    }


class FakeBoundTestnetBroker:
    def __init__(self, connection_id, credential_fingerprint):
        self.account_connection_id = str(connection_id)
        self.account_credential_fingerprint = credential_fingerprint
        self.submissions = 0
        self.current_status = BrokerOrderStatus.OPEN
        self.last_client_order_id = None

    def submit_order(self, request, *, client_order_id):
        self.submissions += 1
        self.last_client_order_id = client_order_id
        return BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="testnet-venue-1",
            status=self.current_status,
            updated_at=datetime.now(UTC),
            executed_quantity=Decimal("0"),
            average_price=None,
        )

    def fetch_order(self, *, client_order_id, symbol):
        return BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="testnet-venue-1",
            status=self.current_status,
            updated_at=datetime.now(UTC),
            executed_quantity=Decimal("0"),
            average_price=None,
        )

    def cancel_order(self, *, client_order_id, symbol):
        self.current_status = BrokerOrderStatus.CANCELLED
        return BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="testnet-venue-1",
            status=self.current_status,
            updated_at=datetime.now(UTC),
            executed_quantity=Decimal("0"),
            average_price=None,
        )

    def fetch_fills(self, *, client_order_id, venue_order_id, symbol):
        return ()


def build_app(tmp_path, *, members=()):
    tmp_path.mkdir(parents=True, exist_ok=True)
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



class FakeSessionBinanceClient(BinanceSpotClient):
    def __init__(self):
        self._environment = "testnet"
        self.calls = []

    @property
    def environment(self):
        return self._environment

    def fetch_spot_symbol_universe(self):
        self.calls.append("symbol_universe")
        return {"BTCUSDT": ("BTC", "USDT"), "ETHUSDT": ("ETH", "USDT")}


def seed_session_connection(app, workspace_id, *, exchange="binance_spot", environment="testnet"):
    with app.state.session_factory() as db:
        owner = db.query(User).filter(User.email == "owner@example.test").one()
        connection = StoredExchangeConnection(
            id=uuid4(),
            workspace_id=workspace_id,
            created_by_user_id=owner.id,
            exchange=exchange,
            label=f"{exchange} {environment}",
            api_key_hint="1234",
            credential_fingerprint="a" * 64,
            credential_ciphertext="encrypted-placeholder",
            credential_key_version=1,
            permission_summary={"environment": environment},
            status="connected",
        )
        db.add(connection)
        db.commit()
        return connection.id


def patch_session_providers(monkeypatch, *, open_orders=None, valuation_status="available"):
    fake_client = FakeSessionBinanceClient()
    clients = ExchangeClients(account=fake_client, trading=fake_client)
    observed_at = datetime.now(UTC)
    raw_account = {
        "accountType": "SPOT",
        "canTrade": True,
        "permissions": ["SPOT"],
        "balances": [
            {"asset": "BTC", "free": "0.1", "locked": "0"},
            {"asset": "USDT", "free": "1000", "locked": "0"},
        ],
    }
    monkeypatch.setattr(execution_api, "_encryption_key", lambda settings: b"k" * 32)
    monkeypatch.setattr(
        execution_api,
        "_decrypt_connection",
        lambda record, key: {"api_environment": record.permission_summary.get("environment", "testnet"), "api_key": "test", "api_secret": "test"},
    )
    monkeypatch.setattr(execution_api, "_clients_for", lambda exchange, credentials: clients)
    monkeypatch.setattr(
        execution_api,
        "_verify_exchange_permissions",
        lambda exchange, clients: {"environment": "testnet", "spot_trading_verified": True},
    )
    def read_snapshot(exchange, clients, *, include_raw_binance_account=False):
        # Match production: capture the symbol registry in the same immutable
        # account snapshot rather than querying it later during session creation.
        symbol_universe = clients.account.fetch_spot_symbol_universe()
        return {
            "exchange": exchange,
            "environment": "testnet",
            "account_scope": "Binance Spot Testnet",
            "assets": [
                {"asset": "BTC", "available_quantity": "0.1", "locked_quantity": "0"},
                {"asset": "USDT", "available_quantity": "1000", "locked_quantity": "0"},
            ],
            "open_orders": open_orders or [],
            "activity_read_available": True,
            "spot_symbol_universe": [
                {"symbol": symbol, "base_asset": pair[0], "quote_asset": pair[1]}
                for symbol, pair in sorted(symbol_universe.items())
            ],
            "spot_symbol_universe_status": "available",
            "_raw_account": raw_account,
            "_account_observed_at": observed_at,
        }

    monkeypatch.setattr(execution_api, "_read_account_snapshot", read_snapshot)
    def build_valuation(*args, **kwargs):
        if valuation_status != "available":
            return {"status": valuation_status, "reason_code": "test"}
        connection_id = kwargs["connection_id"]
        credential_fingerprint_value = kwargs["credential_fingerprint_value"]
        return {
            "status": "available",
            "environment": "testnet",
            "account_connection_id": str(connection_id),
            "account_credential_fingerprint": credential_fingerprint_value,
            "quote_currency": "USDT",
            "total_equity": "7000",
            "gross_exposure": "6000",
        }
    monkeypatch.setattr(execution_api, "_build_testnet_risk_valuation_evidence", build_valuation)
    return fake_client, observed_at




def test_execution_session_requires_admin_and_explicit_exclusive_control(tmp_path, monkeypatch):
    app, workspace_id = build_app(
        tmp_path,
        members=(("viewer", WorkspaceRole.VIEWER),),
    )
    connection_id = seed_session_connection(app, workspace_id)
    fake, _ = patch_session_providers(monkeypatch)
    base = f"/api/v1/workspaces/{workspace_id}/execution/sessions"

    with TestClient(app) as client:
        assert client.post(base, json={"connection_id": str(connection_id)}).status_code == 401
        denied = client.post(
            base,
            headers={"x-test-user": "viewer"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert denied.status_code == 403
        missing_ack = client.post(
            base,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id)},
        )
        assert missing_ack.status_code == 422
        assert fake.calls == []


def test_execution_session_captures_immutable_testnet_baseline_but_remains_blocked(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id = seed_session_connection(app, workspace_id)
    fake, observed_at = patch_session_providers(monkeypatch)
    base = f"/api/v1/workspaces/{workspace_id}/execution/sessions"

    with TestClient(app) as client:
        response = client.post(
            base,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert response.status_code == 201, response.text
        result = response.json()
        session = result["session"]
        assert session["connection_id"] == str(connection_id)
        assert session["exchange"] == "binance_spot"
        assert session["environment"] == "testnet"
        assert session["baseline_equity"] == "7000"
        assert session["peak_equity"] == "7000"
        assert session["status"] == "active"
        assert session["execution_ready"] is False
        assert "account_wide_activity_evidence_not_yet_bound_to_pretrade_risk" in result["readiness_blockers"]
        assert result["baseline_snapshot_hash"]
        assert "credential" not in str(result).lower()
        assert fake.calls == ["symbol_universe"]

        active = client.get(
            f"{base}/active",
            headers={"x-test-user": "owner"},
        )
        assert active.status_code == 200
        assert len(active.json()["sessions"]) == 1
        assert active.json()["sessions"][0]["id"] == session["id"]
        assert active.json()["sessions"][0]["execution_ready"] is False

    with app.state.session_factory() as db:
        row = db.get(StoredExecutionSession, UUID(session["id"]))
        assert row is not None
        assert row.credential_fingerprint == "a" * 64
        assert row.baseline_equity == "7000"
        assert row.started_at is not None
        snapshot = db.get(StoredExchangeAccountSnapshot, row.baseline_snapshot_id)
        assert snapshot is not None
        assert snapshot.captured_at.replace(tzinfo=UTC) == observed_at
        assert snapshot.payload["capture_kind"] == "execution_session_baseline"
        assert snapshot.payload["spot_symbol_universe"] == [
            {"symbol": "BTCUSDT", "base_asset": "BTC", "quote_asset": "USDT"},
            {"symbol": "ETHUSDT", "base_asset": "ETH", "quote_asset": "USDT"},
        ]


def test_execution_session_rejects_open_orders_unpriced_snapshot_and_production(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id = seed_session_connection(app, workspace_id)
    fake, _ = patch_session_providers(monkeypatch, open_orders=[{"symbol": "BTCUSDT", "orderId": "1"}])
    base = f"/api/v1/workspaces/{workspace_id}/execution/sessions"
    with TestClient(app) as client:
        open_orders = client.post(
            base,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert open_orders.status_code == 409
        assert open_orders.json()["detail"]["code"] == "open_orders_must_be_cleared"

        patch_session_providers(monkeypatch, valuation_status="unavailable")
        unpriced = client.post(
            base,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert unpriced.status_code == 409
        assert unpriced.json()["detail"]["code"] == "testnet_account_valuation_unavailable"

    production_app, production_workspace = build_app(tmp_path / "production")
    production_id = seed_session_connection(
        production_app, production_workspace, environment="production"
    )
    patch_session_providers(monkeypatch)
    with TestClient(production_app) as client:
        production = client.post(
            f"/api/v1/workspaces/{production_workspace}/execution/sessions",
            headers={"x-test-user": "owner"},
            json={"connection_id": str(production_id), "exclusive_atlas_control": True},
        )
        assert production.status_code == 409
        assert "Binance Spot Testnet" in production.json()["detail"]


def test_execution_session_only_allows_one_active_session_and_can_be_closed(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id = seed_session_connection(app, workspace_id)
    patch_session_providers(monkeypatch)
    base = f"/api/v1/workspaces/{workspace_id}/execution/sessions"

    with TestClient(app) as client:
        first = client.post(
            base,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert first.status_code == 201, first.text
        second = client.post(
            base,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert second.status_code == 409
        assert second.json()["detail"]["code"] == "execution_session_already_active"

        closed = client.post(
            f"{base}/{first.json()['session']['id']}/close",
            headers={"x-test-user": "owner"},
            json={"reason": "End of sandbox test"},
        )
        assert closed.status_code == 200, closed.text
        assert closed.json()["session"]["status"] == "closed"
        assert client.get(f"{base}/active", headers={"x-test-user": "owner"}).json()["sessions"] == []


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


def test_testnet_order_execution_requires_explicit_confirmation_and_admin(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(
        tmp_path,
        members=(("viewer", WorkspaceRole.VIEWER),),
    )
    connection_id, _ = seed_active_testnet_session(app, workspace_id)
    broker = FakeBoundTestnetBroker(connection_id, "a" * 64)

    def fake_context(db, *, request, workspace_id, body, now):
        return _approved_order_context(
            db, workspace_id=workspace_id, body=body, now=now
        )

    monkeypatch.setattr(execution_api, "_build_testnet_order_pretrade", fake_context)
    monkeypatch.setattr(
        execution_api,
        "build_binance_testnet_adapter",
        lambda db, *, settings, workspace_id, connection_id: broker,
    )
    path = f"/api/v1/workspaces/{workspace_id}/execution/orders/execute"
    body = {
        "intent_id": str(uuid4()),
        "connection_id": str(connection_id),
        "instrument_id": "BTC/USDT",
        "side": "buy",
        "quantity": "0.001",
        "order_type": "market",
        "confirm": False,
    }

    with TestClient(app) as client:
        assert client.post(path, headers={"x-test-user": "viewer"}, json={**body, "confirm": True}).status_code == 403
        response = client.post(path, headers={"x-test-user": "owner"}, json=body)
        assert response.status_code == 422
    assert broker.submissions == 0


def test_testnet_order_execute_is_account_bound_idempotent_and_human_approved(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id, _ = seed_active_testnet_session(app, workspace_id)
    broker = FakeBoundTestnetBroker(connection_id, "a" * 64)

    def fake_context(db, *, request, workspace_id, body, now):
        return _approved_order_context(
            db, workspace_id=workspace_id, body=body, now=now
        )

    monkeypatch.setattr(execution_api, "_build_testnet_order_pretrade", fake_context)
    monkeypatch.setattr(
        execution_api,
        "build_binance_testnet_adapter",
        lambda db, *, settings, workspace_id, connection_id: broker,
    )
    path = f"/api/v1/workspaces/{workspace_id}/execution/orders/execute"
    body = {
        "intent_id": str(uuid4()),
        "connection_id": str(connection_id),
        "instrument_id": "BTC/USDT",
        "side": "buy",
        "quantity": "0.001",
        "order_type": "market",
        "confirm": True,
    }

    with TestClient(app) as client:
        first = client.post(path, headers={"x-test-user": "owner"}, json=body)
        assert first.status_code == 200, first.text
        payload = first.json()
        assert payload["order"]["state"] == "submitted"
        assert payload["order"]["approval_actor_id"]
        assert payload["order"]["account_connection_id"] == str(connection_id)
        assert payload["order"]["account_connection_id"] == broker.account_connection_id
        assert "account_credential_fingerprint" not in payload["order"]
        with app.state.session_factory() as db:
            stored = db.get(StoredExecutionOrder, payload["order"]["order_id"])
            assert stored is not None
            assert stored.account_connection_id == str(connection_id)
            assert stored.account_credential_fingerprint == "a" * 64
        assert payload["risk_evidence"]["environment"] == "testnet"
        persisted_evidence = payload["order"]["pretrade"]["account_evidence"]
        assert persisted_evidence["environment"] == "testnet"
        assert persisted_evidence["account_equity"] == "1000"
        assert "account_credential_fingerprint" not in persisted_evidence

        duplicate = client.post(path, headers={"x-test-user": "owner"}, json=body)
        assert duplicate.status_code == 200, duplicate.text
        assert duplicate.json()["duplicate_request"] is True
        assert duplicate.json()["order"]["order_id"] == payload["order"]["order_id"]

        changed = client.post(
            path,
            headers={"x-test-user": "owner"},
            json={**body, "quantity": "0.002"},
        )
        assert changed.status_code == 409

    assert broker.submissions == 1


def test_testnet_order_reconcile_and_human_cancel_use_bound_adapter(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id, _ = seed_active_testnet_session(app, workspace_id)
    broker = FakeBoundTestnetBroker(connection_id, "a" * 64)

    def fake_context(db, *, request, workspace_id, body, now):
        return _approved_order_context(
            db, workspace_id=workspace_id, body=body, now=now
        )

    monkeypatch.setattr(execution_api, "_build_testnet_order_pretrade", fake_context)
    monkeypatch.setattr(
        execution_api,
        "build_binance_testnet_adapter",
        lambda db, *, settings, workspace_id, connection_id: broker,
    )
    monkeypatch.setattr(execution_api, "_account_bound_testnet_adapter", lambda db, *, request, workspace_id, record: broker)

    base_path = f"/api/v1/workspaces/{workspace_id}/execution"
    body = {
        "intent_id": str(uuid4()),
        "connection_id": str(connection_id),
        "instrument_id": "BTC/USDT",
        "side": "buy",
        "quantity": "0.001",
        "order_type": "market",
        "confirm": True,
    }

    with TestClient(app) as client:
        created = client.post(
            f"{base_path}/orders/execute",
            headers={"x-test-user": "owner"},
            json=body,
        )
        assert created.status_code == 200, created.text
        order_id = created.json()["order"]["order_id"]

        reconciled = client.post(
            f"{base_path}/orders/{order_id}/reconcile",
            headers={"x-test-user": "owner"},
        )
        assert reconciled.status_code == 200, reconciled.text
        assert reconciled.json()["order"]["state"] == "submitted"

        cancelled = client.post(
            f"{base_path}/orders/{order_id}/cancel",
            headers={"x-test-user": "owner"},
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["order"]["state"] == "cancelled"

    assert broker.submissions == 1


def test_blocked_pretrade_is_persisted_but_never_submitted(tmp_path, monkeypatch):
    app, workspace_id = build_app(tmp_path)
    connection_id, _ = seed_active_testnet_session(app, workspace_id)
    broker = FakeBoundTestnetBroker(connection_id, "a" * 64)

    def blocked_context(db, *, request, workspace_id, body, now):
        execution_request, decision, session, connection, evidence = _approved_order_context(
            db, workspace_id=workspace_id, body=body, now=now
        )
        blocked = PreTradeDecision(
            decision_id=f"decision-{uuid4().hex}",
            intent_id=execution_request.intent.intent_id,
            evaluated_at=now,
            compliance_decision=ComplianceDecision(
                policy_checks_passed=False,
                code="asset_class_disabled",
                explanation="test compliance rejection",
                policy_version="0.2.0",
                review_required=False,
            ),
            risk_decision=decision.risk_decision,
            review=None,
            allowed=False,
            intent_fingerprint=order_intent_fingerprint(execution_request.intent),
        )
        return execution_request, blocked, session, connection, evidence

    monkeypatch.setattr(execution_api, "_build_testnet_order_pretrade", blocked_context)
    monkeypatch.setattr(
        execution_api,
        "build_binance_testnet_adapter",
        lambda db, *, settings, workspace_id, connection_id: broker,
    )
    path = f"/api/v1/workspaces/{workspace_id}/execution/orders/execute"
    body = {
        "intent_id": str(uuid4()),
        "connection_id": str(connection_id),
        "instrument_id": "BTC/USDT",
        "side": "buy",
        "quantity": "0.001",
        "order_type": "market",
        "confirm": True,
    }

    with TestClient(app) as client:
        response = client.post(path, headers={"x-test-user": "owner"}, json=body)
        assert response.status_code == 200, response.text
        assert response.json()["order"]["state"] == "blocked"
        assert response.json()["order"]["account_connection_id"] == str(connection_id)

        duplicate = client.post(path, headers={"x-test-user": "owner"}, json=body)
        assert duplicate.status_code == 200, duplicate.text
        assert duplicate.json()["duplicate_request"] is True
        assert duplicate.json()["order"]["state"] == "blocked"

    assert broker.submissions == 0


def test_execution_readiness_requires_admin_and_always_fails_closed_without_daily_history(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(
        tmp_path,
        members=(("viewer", WorkspaceRole.VIEWER),),
    )
    connection_id = seed_session_connection(app, workspace_id)
    patch_session_providers(monkeypatch)
    session_path = f"/api/v1/workspaces/{workspace_id}/execution/sessions"
    readiness_path = f"/api/v1/workspaces/{workspace_id}/execution/readiness"

    with TestClient(app) as client:
        unauthenticated = client.get(readiness_path)
        assert unauthenticated.status_code == 401
        denied = client.get(readiness_path, headers={"x-test-user": "viewer"})
        assert denied.status_code == 403

        started = client.post(
            session_path,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert started.status_code == 201, started.text

        response = client.get(readiness_path, headers={"x-test-user": "owner"})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["halted"] is False
        assert payload["execution_ready"] is False
        assert payload["order_submission_enabled"] is False
        assert payload["autonomous_order_submission_enabled"] is False
        assert payload["supervised_testnet_order_routes_available"] is True
        assert len(payload["sessions"]) == 1
        session_result = payload["sessions"][0]
        assert session_result["daily_baseline"]["status"] == "unavailable"
        assert session_result["latest_account_snapshot"]["status"] == "fresh"
        assert session_result["activity_coverage"]["status"] == "not_established"
        assert session_result["activity_coverage"]["orders_today"] is None
        assert session_result["activity_coverage"]["daily_loss"] is None
        assert session_result["supervised_testnet_order_routes_available"] is True
        assert session_result["autonomous_order_submission_enabled"] is False
        blocker_codes = {
            item["code"] for item in session_result["readiness_blockers"]
        }
        assert "utc_daily_baseline_missing" in blocker_codes
        assert "account_wide_activity_coverage_not_established" in blocker_codes
        assert "autonomous_order_execution_not_enabled" in blocker_codes
        assert "binance-testnet-private-secret" not in response.text
        assert "api_secret" not in response.text.lower()


def test_execution_readiness_reports_missing_session_and_workspace_halt(tmp_path):
    app, workspace_id = build_app(tmp_path)
    base = f"/api/v1/workspaces/{workspace_id}/execution"

    with app.state.session_factory() as db:
        db.add(StoredExecutionHalt(
            workspace_id=workspace_id,
            halted=True,
            reason="Readiness test halt",
            actor_id="test-owner",
            updated_at=datetime.now(UTC),
        ))
        db.commit()

    with TestClient(app) as client:
        response = client.get(f"{base}/readiness", headers={"x-test-user": "owner"})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["halted"] is True
        assert payload["execution_ready"] is False
        assert payload["order_submission_enabled"] is False
        assert payload["sessions"] == []
        assert {item["code"] for item in payload["readiness_blockers"]} == {
            "active_execution_session_required",
            "workspace_execution_halted",
        }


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
