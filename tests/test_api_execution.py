from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from atlas_quant.api import execution as execution_api
from atlas_quant.api.auth import AuthenticatedPrincipal
from atlas_quant.api.exchange_connections import ExchangeClients
from atlas_quant.api.main import create_app
from atlas_quant.api.models import (
    Base,
    StoredExchangeAccountSnapshot,
    StoredDailyAccountBaseline,
    StoredExchangeConnection,
    StoredExecutionHalt,
    StoredExecutionSession,
    User,
    WorkspaceMembership,
    WorkspaceRole,
)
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
    def read_account_snapshot(exchange, clients, include_raw_binance_account):
        assert exchange == "binance_spot"
        assert include_raw_binance_account is True
        symbol_universe = clients.account.fetch_spot_symbol_universe()
        return {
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

    monkeypatch.setattr(execution_api, "_read_account_snapshot", read_account_snapshot)
    def build_valuation(*args, **kwargs):
        if valuation_status != "available":
            return {"status": valuation_status, "reason_code": "test"}
        return {
            "status": "available",
            "scope": "binance_spot_testnet_account_mark_to_market",
            "environment": "testnet",
            "account_connection_id": str(kwargs["connection_id"]),
            "account_credential_fingerprint": kwargs["credential_fingerprint_value"],
            "quote_currency": "USDT",
            "total_equity": "7000",
            "gross_exposure": "6000",
        }
    monkeypatch.setattr(execution_api, "_build_testnet_risk_valuation_evidence", build_valuation)
    return fake_client, observed_at




def seed_daily_baseline(
    app,
    workspace_id,
    connection_id,
    baseline_at,
    *,
    btc_available="0.1",
    usdt_available="1000",
    total_equity="7000",
    gross_exposure="6000",
):
    assets = [
        {"asset": "BTC", "available_quantity": btc_available, "locked_quantity": "0"},
        {"asset": "USDT", "available_quantity": usdt_available, "locked_quantity": "0"},
    ]
    payload = {
        "environment": "testnet",
        "account_scope": "Binance Spot Testnet",
        "assets": assets,
        "open_orders": [],
        "spot_symbol_universe": [
            {"symbol": "BTCUSDT", "base_asset": "BTC", "quote_asset": "USDT"},
            {"symbol": "ETHUSDT", "base_asset": "ETH", "quote_asset": "USDT"},
        ],
        "risk_valuation": {
            "status": "available",
            "environment": "testnet",
            "account_connection_id": str(connection_id),
            "account_credential_fingerprint": "a" * 64,
            "quote_currency": "USDT",
            "anchor_instrument_id": "BTC/USDT",
            "total_equity": total_equity,
            "gross_exposure": gross_exposure,
        },
        "capture_kind": "scheduled_utc_daily_baseline",
    }
    with app.state.session_factory() as db:
        source = StoredExchangeAccountSnapshot(
            workspace_id=workspace_id,
            connection_id=connection_id,
            exchange="binance_spot",
            captured_at=baseline_at,
            payload=payload,
            content_hash=execution_api._session_snapshot_hash(
                workspace_id,
                connection_id,
                "binance_spot",
                baseline_at,
                payload,
            ),
        )
        db.add(source)
        db.flush()
        content_hash = execution_api._baseline_hash(
            workspace_id=workspace_id,
            connection_id=connection_id,
            source_snapshot_id=source.id,
            exchange="binance_spot",
            utc_date=baseline_at.date(),
            baseline_at=baseline_at,
            credential_fingerprint="a" * 64,
            source_snapshot_hash=source.content_hash,
            quote_currency="USDT",
            total_equity=total_equity,
            gross_exposure=gross_exposure,
        )
        baseline = StoredDailyAccountBaseline(
            workspace_id=workspace_id,
            connection_id=connection_id,
            source_snapshot_id=source.id,
            exchange="binance_spot",
            environment="testnet",
            utc_date=baseline_at.date(),
            baseline_at=baseline_at,
            credential_fingerprint="a" * 64,
            source_snapshot_hash=source.content_hash,
            quote_currency="USDT",
            total_equity=total_equity,
            gross_exposure=gross_exposure,
            content_hash=content_hash,
        )
        db.add(baseline)
        db.commit()
        return baseline.id, source.id


def patch_activity_refresh(
    monkeypatch,
    *,
    orders_complete=True,
    fills_complete=True,
    extra_asset=None,
    open_orders=None,
    btc_free="0.1",
    usdt_free="1000",
):
    observed_at = datetime.now(UTC)
    raw_balances = [
        {"asset": "BTC", "free": btc_free, "locked": "0"},
        {"asset": "USDT", "free": usdt_free, "locked": "0"},
    ]
    if extra_asset is not None:
        raw_balances.append({"asset": extra_asset, "free": "0.0001", "locked": "0"})
    raw_account = {
        "accountType": "SPOT",
        "canTrade": True,
        "permissions": ["SPOT"],
        "balances": raw_balances,
    }

    def read_snapshot(exchange, clients, include_raw_binance_account):
        return {
            "environment": "testnet",
            "account_scope": "Binance Spot Testnet",
            "assets": [
                {
                    "asset": row["asset"],
                    "available_quantity": row["free"],
                    "locked_quantity": row["locked"],
                }
                for row in raw_balances
            ],
            "open_orders": open_orders or [],
            "activity_read_available": True,
            "spot_symbol_universe": [
                {"symbol": "BTCUSDT", "base_asset": "BTC", "quote_asset": "USDT"},
                {"symbol": "ETHUSDT", "base_asset": "ETH", "quote_asset": "USDT"},
            ],
            "spot_symbol_universe_status": "available",
            "_raw_account": raw_account,
            "_account_observed_at": observed_at,
        }

    def fetch_history(*args, **kwargs):
        return SimpleNamespace(
            symbol="BTCUSDT",
            start_time_ms=kwargs["start_time_ms"],
            end_time_ms=kwargs["end_time_ms"],
            orders=(),
            fills=(),
            orders_complete=orders_complete,
            fills_complete=fills_complete,
            order_requests=1,
            fill_requests=1,
            unresolved_order_windows=(),
            unresolved_fill_windows=(),
            complete=orders_complete and fills_complete,
        )

    monkeypatch.setattr(execution_api, "_read_account_snapshot", read_snapshot)
    monkeypatch.setattr(execution_api, "fetch_binance_spot_activity_window", fetch_history)
    return observed_at



def patch_order_execution_valuation(
    monkeypatch,
    *,
    btc_quantity="0.01",
    usdt_quantity="6400",
    anchor_price="60000",
):
    def build_valuation(account, client, **kwargs):
        btc_value = Decimal(btc_quantity) * Decimal(anchor_price)
        usdt_value = Decimal(usdt_quantity)
        observed_at = kwargs["account_observed_at"]
        return {
            "status": "available",
            "scope": "binance_spot_testnet_account_mark_to_market",
            "environment": "testnet",
            "account_connection_id": str(kwargs["connection_id"]),
            "account_credential_fingerprint": kwargs["credential_fingerprint_value"],
            "quote_currency": "USDT",
            "anchor_instrument_id": "BTC/USDT",
            "captured_at": observed_at.isoformat(),
            "account_observed_at": observed_at.isoformat(),
            "valuation_checked_at": observed_at.isoformat(),
            "market_data_at": observed_at.isoformat(),
            "anchor_price": anchor_price,
            "total_equity": format(btc_value + usdt_value, "f"),
            "available_quote_balance": format(usdt_value, "f"),
            "gross_exposure": format(btc_value, "f"),
            "prices": {"BTCUSDT": anchor_price},
            "assets": [
                {
                    "asset": "BTC",
                    "available_quantity": btc_quantity,
                    "locked_quantity": "0",
                    "unit_price": anchor_price,
                    "available_value": format(btc_value, "f"),
                    "total_value": format(btc_value, "f"),
                },
                {
                    "asset": "USDT",
                    "available_quantity": usdt_quantity,
                    "locked_quantity": "0",
                    "unit_price": "1",
                    "available_value": format(usdt_value, "f"),
                    "total_value": format(usdt_value, "f"),
                },
            ],
        }

    monkeypatch.setattr(
        execution_api,
        "_build_testnet_risk_valuation_evidence",
        build_valuation,
    )


class FakeExecutionBroker:
    def __init__(self, *, account_connection_id, account_credential_fingerprint):
        self.account_connection_id = account_connection_id
        self.account_credential_fingerprint = account_credential_fingerprint
        self.submit_calls = []
        self.cancel_calls = []

    def submit_order(self, execution_request, *, client_order_id):
        self.submit_calls.append((execution_request, client_order_id))
        return BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="testnet-order-1",
            status=BrokerOrderStatus.OPEN,
            updated_at=datetime.now(UTC),
        )

    def fetch_order(self, *, client_order_id, symbol):
        return BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="testnet-order-1",
            status=BrokerOrderStatus.OPEN,
            updated_at=datetime.now(UTC),
        )

    def cancel_order(self, *, client_order_id, symbol):
        self.cancel_calls.append((client_order_id, symbol))
        return BrokerOrderReceipt(
            client_order_id=client_order_id,
            venue_order_id="testnet-order-1",
            status=BrokerOrderStatus.CANCELLED,
            updated_at=datetime.now(UTC),
        )

    def fetch_fills(self, *, client_order_id, venue_order_id, symbol):
        return ()


def test_authenticated_btc_testnet_order_proposal_approval_submit_and_cancel(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id = seed_session_connection(app, workspace_id)
    _, opening_at = patch_session_providers(monkeypatch)
    sessions_path = f"/api/v1/workspaces/{workspace_id}/execution/sessions"

    fake_broker = FakeExecutionBroker(
        account_connection_id=str(connection_id),
        account_credential_fingerprint="a" * 64,
    )
    monkeypatch.setattr(
        execution_api,
        "build_binance_testnet_adapter",
        lambda db, *, settings, workspace_id, connection_id: fake_broker,
    )

    with TestClient(app) as client:
        started = client.post(
            sessions_path,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert started.status_code == 201, started.text
        session_id = started.json()["session"]["id"]

        seed_daily_baseline(
            app,
            workspace_id,
            connection_id,
            opening_at,
            btc_available="0.01",
            usdt_available="6400",
            total_equity="7000",
            gross_exposure="600",
        )
        patch_activity_refresh(
            monkeypatch,
            btc_free="0.01",
            usdt_free="6400",
        )
        patch_order_execution_valuation(
            monkeypatch,
            btc_quantity="0.01",
            usdt_quantity="6400",
            anchor_price="60000",
        )

        refreshed = client.post(
            f"{sessions_path}/{session_id}/refresh-evidence",
            headers={"x-test-user": "owner"},
        )
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["activity_coverage"]["status"] == "complete"

        orders_path = f"/api/v1/workspaces/{workspace_id}/execution/orders"
        proposal = client.post(
            f"{orders_path}/proposals",
            headers={"x-test-user": "owner"},
            json={
                "session_id": session_id,
                "side": "buy",
                "quantity": "0.001",
                "order_type": "market",
                "time_in_force": "GTC",
            },
        )
        assert proposal.status_code == 201, proposal.text
        proposed = proposal.json()
        order_id = proposed["order"]["order_id"]
        assert proposed["order"]["state"] == "awaiting_approval"
        assert proposed["pretrade"]["allowed"] is True
        assert proposed["order_submitted"] is False
        assert proposed["account_connection_id"] == str(connection_id)

        no_approval = client.post(
            f"{orders_path}/{order_id}/submit",
            headers={"x-test-user": "owner"},
        )
        assert no_approval.status_code == 409
        assert no_approval.json()["detail"]["code"] == "execution_order_not_approved"
        assert fake_broker.submit_calls == []

        approved = client.post(
            f"{orders_path}/{order_id}/approve",
            headers={"x-test-user": "owner"},
            json={"approval_confirmation": True},
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["order"]["state"] == "approved"
        assert approved.json()["order"]["account_connection_id"] == str(connection_id)
        assert approved.json()["order"]["account_credential_fingerprint"] == "a" * 64
        assert approved.json()["order_submitted"] is False

        submitted = client.post(
            f"{orders_path}/{order_id}/submit",
            headers={"x-test-user": "owner"},
        )
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["outcome"] == "submitted"
        assert submitted.json()["order"]["state"] == "submitted"
        assert submitted.json()["order"]["venue_order_id"] == "testnet-order-1"
        assert len(fake_broker.submit_calls) == 1
        client_order_id = fake_broker.submit_calls[0][1]
        assert client_order_id == submitted.json()["order"]["client_order_id"]

        cancelled = client.post(
            f"{orders_path}/{order_id}/cancel",
            headers={"x-test-user": "owner"},
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["order"]["state"] == "cancelled"
        assert fake_broker.cancel_calls == [(client_order_id, "BTC/USDT")]
        assert len(fake_broker.submit_calls) == 1


def test_execution_proposal_and_approval_require_fresh_matching_evidence(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id = seed_session_connection(app, workspace_id)
    _, opening_at = patch_session_providers(monkeypatch)
    sessions_path = f"/api/v1/workspaces/{workspace_id}/execution/sessions"
    with TestClient(app) as client:
        started = client.post(
            sessions_path,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert started.status_code == 201, started.text
        session_id = started.json()["session"]["id"]
        seed_daily_baseline(
            app,
            workspace_id,
            connection_id,
            opening_at,
            btc_available="0.01",
            usdt_available="6400",
            total_equity="7000",
            gross_exposure="600",
        )
        patch_activity_refresh(monkeypatch, btc_free="0.01", usdt_free="6400")
        patch_order_execution_valuation(monkeypatch)
        refreshed = client.post(
            f"{sessions_path}/{session_id}/refresh-evidence",
            headers={"x-test-user": "owner"},
        )
        assert refreshed.status_code == 200, refreshed.text

        orders_path = f"/api/v1/workspaces/{workspace_id}/execution/orders"
        proposal = client.post(
            f"{orders_path}/proposals",
            headers={"x-test-user": "owner"},
            json={
                "session_id": session_id,
                "side": "buy",
                "quantity": "0.001",
                "order_type": "market",
                "time_in_force": "GTC",
            },
        )
        assert proposal.status_code == 201, proposal.text
        order_id = proposal.json()["order"]["order_id"]

        with app.state.session_factory() as db:
            row = db.query(StoredExchangeAccountSnapshot).filter(
                StoredExchangeAccountSnapshot.connection_id == connection_id,
            ).all()
            evidence = [
                item for item in row
                if item.payload.get("capture_kind") == "execution_session_activity_evidence"
            ][0]
            evidence.payload = {**evidence.payload, "tampered": True}
            db.commit()

        approval = client.post(
            f"{orders_path}/{order_id}/approve",
            headers={"x-test-user": "owner"},
            json={"approval_confirmation": True},
        )
        assert approval.status_code == 409
        assert approval.json()["detail"]["code"] == "account_activity_evidence_stale_or_invalid"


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
        assert "allowed_instrument_activity_coverage_not_yet_established" in result["readiness_blockers"]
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
        assert len(payload["sessions"]) == 1
        session_result = payload["sessions"][0]
        assert session_result["daily_baseline"]["status"] == "unavailable"
        assert session_result["latest_account_snapshot"]["status"] == "fresh"
        assert session_result["activity_coverage"]["status"] == "not_established"
        assert session_result["activity_coverage"]["orders_today"] is None
        assert session_result["activity_coverage"]["daily_loss"] is None
        blocker_codes = {
            item["code"] for item in session_result["readiness_blockers"]
        }
        assert "utc_daily_baseline_missing" in blocker_codes
        assert "allowed_instrument_activity_coverage_not_established" in blocker_codes
        assert "authenticated_order_lifecycle_not_enabled" not in blocker_codes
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



def test_refresh_execution_evidence_reconciles_btc_usdt_and_updates_readiness(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id = seed_session_connection(app, workspace_id)
    _, session_observed_at = patch_session_providers(monkeypatch)
    sessions_path = f"/api/v1/workspaces/{workspace_id}/execution/sessions"

    with TestClient(app) as client:
        started = client.post(
            sessions_path,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert started.status_code == 201, started.text
        session_id = started.json()["session"]["id"]

        seed_daily_baseline(app, workspace_id, connection_id, session_observed_at)
        activity_observed_at = patch_activity_refresh(monkeypatch)

        refreshed = client.post(
            f"{sessions_path}/{session_id}/refresh-evidence",
            headers={"x-test-user": "owner"},
        )
        assert refreshed.status_code == 200, refreshed.text
        coverage = refreshed.json()["activity_coverage"]
        assert coverage["status"] == "complete"
        assert coverage["risk_evidence_available"] is True
        assert coverage["scope"] == "atlas_allowed_spot_instruments"
        assert coverage["required_symbols"] == ["BTCUSDT"]
        assert coverage["orders_today"] == 0
        assert coverage["daily_loss"] == "0"
        assert refreshed.json()["order_submission_enabled"] is False

        readiness = client.get(
            f"/api/v1/workspaces/{workspace_id}/execution/readiness",
            headers={"x-test-user": "owner"},
        )
        assert readiness.status_code == 200, readiness.text
        session_result = readiness.json()["sessions"][0]
        assert session_result["activity_coverage"]["status"] == "complete"
        assert session_result["activity_coverage"]["orders_today"] == 0
        assert session_result["activity_coverage"]["daily_loss"] == "0"
        blockers = {item["code"] for item in session_result["readiness_blockers"]}
        assert "allowed_instrument_activity_coverage_not_established" not in blockers
        assert "authenticated_order_lifecycle_not_enabled" not in blockers
        assert readiness.json()["execution_ready"] is True
        assert readiness.json()["order_submission_enabled"] is True

    with app.state.session_factory() as db:
        rows = db.query(StoredExchangeAccountSnapshot).filter(
            StoredExchangeAccountSnapshot.connection_id == connection_id,
        ).all()
        rows = [
            item for item in rows
            if item.payload.get("capture_kind") == "execution_session_activity_evidence"
        ]
        assert len(rows) == 1
        row = rows[0]
        assert row.content_hash == execution_api._session_snapshot_hash(
            workspace_id,
            connection_id,
            "binance_spot",
            row.captured_at.replace(tzinfo=UTC) if row.captured_at.tzinfo is None else row.captured_at,
            row.payload,
        )
        assert row.payload["activity_evidence"][0]["symbol"] == "BTCUSDT"
        assert row.payload["activity_coverage"]["captured_at"] == activity_observed_at.isoformat()


def test_incomplete_activity_page_is_persisted_as_unavailable_risk_evidence(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id = seed_session_connection(app, workspace_id)
    _, session_observed_at = patch_session_providers(monkeypatch)
    sessions_path = f"/api/v1/workspaces/{workspace_id}/execution/sessions"

    with TestClient(app) as client:
        started = client.post(
            sessions_path,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert started.status_code == 201, started.text
        session_id = started.json()["session"]["id"]
        seed_daily_baseline(app, workspace_id, connection_id, session_observed_at)
        patch_activity_refresh(monkeypatch, fills_complete=False)

        refreshed = client.post(
            f"{sessions_path}/{session_id}/refresh-evidence",
            headers={"x-test-user": "owner"},
        )
        assert refreshed.status_code == 200, refreshed.text
        coverage = refreshed.json()["activity_coverage"]
        assert coverage["status"] == "incomplete"
        assert coverage["risk_evidence_available"] is False
        assert coverage["orders_today"] is None
        assert coverage["daily_loss"] is None
        assert "ACTIVITY_HISTORY_INCOMPLETE" in coverage["rejection_codes"]

        readiness = client.get(
            f"/api/v1/workspaces/{workspace_id}/execution/readiness",
            headers={"x-test-user": "owner"},
        )
        assert readiness.status_code == 200
        session_result = readiness.json()["sessions"][0]
        assert session_result["activity_coverage"]["status"] == "not_established"
        assert session_result["activity_coverage"]["orders_today"] is None
        assert session_result["activity_coverage"]["daily_loss"] is None
        assert "allowed_instrument_activity_coverage_not_established" in {
            item["code"] for item in session_result["readiness_blockers"]
        }


def test_activity_refresh_rejects_other_assets_and_open_orders(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(tmp_path)
    connection_id = seed_session_connection(app, workspace_id)
    _, session_observed_at = patch_session_providers(monkeypatch)
    sessions_path = f"/api/v1/workspaces/{workspace_id}/execution/sessions"

    with TestClient(app) as client:
        started = client.post(
            sessions_path,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert started.status_code == 201, started.text
        session_id = started.json()["session"]["id"]
        seed_daily_baseline(app, workspace_id, connection_id, session_observed_at)

        patch_activity_refresh(monkeypatch, extra_asset="BNB")
        unsupported = client.post(
            f"{sessions_path}/{session_id}/refresh-evidence",
            headers={"x-test-user": "owner"},
        )
        assert unsupported.status_code == 409
        assert unsupported.json()["detail"]["code"] == "unsupported_session_asset"

        patch_activity_refresh(monkeypatch, open_orders=[{"symbol": "BTCUSDT", "orderId": "99"}])
        open_orders = client.post(
            f"{sessions_path}/{session_id}/refresh-evidence",
            headers={"x-test-user": "owner"},
        )
        assert open_orders.status_code == 409
        assert open_orders.json()["detail"]["code"] == "open_orders_must_be_cleared"


def test_activity_refresh_requires_authorized_workspace_admin_and_daily_baseline(
    tmp_path, monkeypatch
):
    app, workspace_id = build_app(
        tmp_path,
        members=(("viewer", WorkspaceRole.VIEWER),),
    )
    connection_id = seed_session_connection(app, workspace_id)
    patch_session_providers(monkeypatch)
    sessions_path = f"/api/v1/workspaces/{workspace_id}/execution/sessions"

    with TestClient(app) as client:
        started = client.post(
            sessions_path,
            headers={"x-test-user": "owner"},
            json={"connection_id": str(connection_id), "exclusive_atlas_control": True},
        )
        assert started.status_code == 201, started.text
        session_id = started.json()["session"]["id"]
        patch_activity_refresh(monkeypatch)

        denied = client.post(f"{sessions_path}/{session_id}/refresh-evidence")
        assert denied.status_code == 401
        viewer = client.post(
            f"{sessions_path}/{session_id}/refresh-evidence",
            headers={"x-test-user": "viewer"},
        )
        assert viewer.status_code == 403
        missing_baseline = client.post(
            f"{sessions_path}/{session_id}/refresh-evidence",
            headers={"x-test-user": "owner"},
        )
        assert missing_baseline.status_code == 409
        assert missing_baseline.json()["detail"]["code"] == "utc_daily_baseline_missing"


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
