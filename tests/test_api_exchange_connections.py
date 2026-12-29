from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import select

from atlas_quant.api import exchange_connections
from atlas_quant.api.auth import AuthenticatedPrincipal
from atlas_quant.api.exchange_credential_vault import decrypt_credentials
from atlas_quant.api.main import create_app
from atlas_quant.api.models import (
    Base,
    StoredExchangeAccountSnapshot,
    StoredExchangeConnection,
    User,
    WorkspaceMembership,
    WorkspaceRole,
)
from atlas_quant.api.settings import Settings
from atlas_quant.api.workspaces import create_workspace
from atlas_quant.execution.binance_readonly import (
    BinanceSpotClient,
    BinanceSpotPriceSnapshot,
)
from atlas_quant.execution.bitget_readonly import BitgetUTAClient


ENCRYPTION_KEY = "42" * 32


class FakeBinanceReadOnlyClient(BinanceSpotClient):
    """A deterministic exchange double that has only the real read-only interface."""

    instances = []

    def __init__(self, *args, **kwargs):
        self.calls = []
        self._environment = kwargs.get("environment", "production")
        self.__class__.instances.append(self)

    def sync_server_time(self):
        self.calls.append("server_time")
        return {"serverTime": 1_800_000_000_000}

    def verify_spot_testnet_access(self):
        self.calls.append("testnet_account_capability")
        assert self.environment == "testnet"
        return {
            "reading": True,
            "account_spot_trading_enabled": True,
            "spot_trading": False,
            "spot_trading_verified": False,
            "key_trade_permission_verified": False,
            "verification_method": "signed_spot_account_canTrade",
            "signature_type": "hmac",
            "ip_restricted": None,
            "withdrawals": False,
            "transfers": False,
            "margin": False,
            "futures": False,
        }

    def test_spot_order_permission(self, *, symbol="BTCUSDT", quote_order_qty="10"):
        assert self.environment == "testnet"
        self.calls.append(("non_executing_order_test", symbol, quote_order_qty))
        return {
            "validated": True,
            "matching_engine_submission": False,
            "symbol": symbol,
            "quote_order_qty": quote_order_qty,
        }

    def verify_spot_trading_permissions(self):
        self.calls.append("permissions")
        return {
            "reading": True,
            "ip_restricted": False,
            "withdrawals": False,
            "transfers": False,
            "spot_trading": True,
            "signature_type": "hmac",
        }

    def fetch_account(self):
        self.calls.append("account")
        return {
            "accountType": "SPOT",
            "canTrade": True,
            "permissions": ["SPOT"],
            "balances": [
                {"asset": "BTC", "free": "0.125", "locked": "0.025"},
                {"asset": "USDT", "free": "1200.00", "locked": "0"},
                {"asset": "ZERO", "free": "0", "locked": "0"},
            ],
        }

    def fetch_spot_price_snapshot(self, symbols):
        self.calls.append(("spot_price_snapshot", tuple(symbols)))
        return BinanceSpotPriceSnapshot(
            environment=self.environment,
            retrieved_at=datetime.now(UTC) - timedelta(seconds=2),
            prices=tuple(
                (symbol, Decimal("60000") if symbol == "BTCUSDT" else Decimal("1"))
                for symbol in symbols
            ),
        )

    def fetch_open_orders(self, symbol=None):
        self.calls.append(("open_orders", symbol))
        return [{
            "symbol": "BTCUSDT",
            "orderId": 1001,
            "side": "BUY",
            "type": "LIMIT",
            "price": "60000",
            "origQty": "0.01",
            "executedQty": "0.002",
            "status": "PARTIALLY_FILLED",
            "time": 1_800_000_000_000,
        }]

    def fetch_all_orders(self, symbol, *, start_time_ms, end_time_ms, limit=1000):
        self.calls.append(("all_orders", symbol, start_time_ms, end_time_ms, limit))
        return [{
            **self.fetch_open_orders(symbol)[0],
            "time": start_time_ms,
        }]

    def fetch_my_trades(self, symbol, *, limit=100, start_time_ms=None, end_time_ms=None):
        self.calls.append(("my_trades", symbol, limit, start_time_ms, end_time_ms))
        return [{
            "symbol": symbol,
            "id": 5001,
            "orderId": 1001,
            "isBuyer": True,
            "price": "60000",
            "qty": "0.002",
            "quoteQty": "120",
            "commission": "0.000002",
            "commissionAsset": "BTC",
            "time": start_time_ms if start_time_ms is not None else 1_800_000_000_000,
        }]


class FakeBitgetUTAClient(BitgetUTAClient):
    """Test double for separately-scoped account-read and Spot-trade keys."""

    instances = []

    def __init__(self, api_key, *args, **kwargs):
        self.api_key = api_key
        self._environment = kwargs.get("environment", "production")
        self.is_trade_key = "trade" in api_key
        self.calls = []
        self.__class__.instances.append(self)

    def fetch_account_info(self):
        self.calls.append("account_info")
        if self.is_trade_key:
            return {
                "code": "00000",
                "data": {
                    "userId": "same-bitget-account",
                    "permType": "read-and-write",
                    "permissions": ["uta_trade"],
                    "ips": "203.0.113.10",
                },
            }
        return {
            "code": "00000",
            "data": {
                "userId": "same-bitget-account",
                "permType": "read-only",
                "permissions": ["uta_mgt"],
                "ips": "203.0.113.10",
            },
        }

    def verify_account_read_permissions(self):
        self.calls.append("account_read_permissions")
        if self.is_trade_key:
            raise exchange_connections.BitgetReadOnlyError("account key must be read-only with UTA management only")
        return {
            "user_id": "same-bitget-account",
            "permType": "read-only",
            "permissions": ["uta_mgt"],
            "ip_whitelist_configured": True,
            "account_read": True,
            "trading": False,
            "withdraw_permission": False,
        }

    def verify_spot_trading_permissions(self):
        self.calls.append("spot_trade_permissions")
        if not self.is_trade_key:
            raise exchange_connections.BitgetReadOnlyError("trade key must be read-and-write with UTA trade only")
        return {
            "user_id": "same-bitget-account",
            "permType": "read-and-write",
            "permissions": ["uta_trade"],
            "ip_whitelist_configured": True,
            "withdraw_permission": False,
            "transfer_permission": False,
            "management_write_scope": False,
            "spot_trading": True,
        }

    def fetch_account_settings(self):
        self.calls.append("settings")
        return {"code": "00000", "data": {"accountMode": "unified", "accountLevel": "UTA"}}

    def fetch_account_assets(self):
        self.calls.append("assets")
        return {
            "code": "00000",
            "data": {
                "accountEquity": "1250.50",
                "usdtEquity": "1200.00",
                "unrealisedPnl": "12.50",
                "assets": [{
                    "coin": "USDT",
                    "equity": "1200",
                    "usdValue": "1200",
                    "balance": "1200",
                    "available": "1150",
                    "locked": "50",
                    "debt": "0",
                }],
            },
        }

    def _require_trade_read_scope(self):
        self.calls.append("trade_read_verified")
        if not self.is_trade_key:
            raise exchange_connections.BitgetReadOnlyError("trade key is required")

    def fetch_open_orders(self, *, symbol=None, limit=100):
        self.calls.append(("open_orders", symbol, limit))
        return {"code": "00000", "data": {"list": [{
            "symbol": symbol or "BTCUSDT",
            "orderId": "bg-order-1",
            "side": "buy",
            "orderType": "limit",
            "price": "60000",
            "qty": "0.01",
            "cumExecQty": "0.005",
            "orderStatus": "partially_filled",
            "createdTime": "1800000000000",
        }]}}

    def fetch_order_history(self, *, symbol=None, start_time_ms, end_time_ms, limit=100):
        self.calls.append(("history", symbol, limit))
        return {"code": "00000", "data": {"list": []}}

    def fetch_fills(self, *, symbol=None, start_time_ms, end_time_ms, limit=100):
        self.calls.append(("fills", symbol, limit))
        return {"code": "00000", "data": {"list": [{
            "symbol": symbol or "BTCUSDT",
            "execId": "bg-fill-1",
            "orderId": "bg-order-1",
            "side": "buy",
            "execPrice": "60000",
            "execQty": "0.005",
            "execValue": "300",
            "createdTime": "1800000000000",
        }]}}


def build_app(tmp_path, *, members=()):
    database_path = tmp_path / "exchange-connections.sqlite3"
    app = create_app(Settings(
        environment="test",
        database_url=f"sqlite+pysqlite:///{database_path.as_posix()}",
        exchange_encryption_key=ENCRYPTION_KEY,
    ))
    Base.metadata.create_all(app.state.database_engine)

    with app.state.session_factory() as db:
        owner = User(email="owner@example.test", display_name="Owner")
        db.add(owner)
        db.flush()
        workspace = create_workspace(db, owner_user_id=owner.id, name="Atlas account workspace")
        users = {"owner": owner.id}
        for key, role in members:
            member = User(email=f"{key}@example.test", display_name=key)
            db.add(member)
            db.flush()
            db.add(WorkspaceMembership(
                user_id=member.id,
                workspace_id=workspace.id,
                role=role.value,
            ))
            users[key] = member.id
        db.commit()
        workspace_id = workspace.id

    @app.middleware("http")
    async def trusted_test_identity(request, call_next):
        alias = request.headers.get("x-test-user", "")
        user_id = users.get(alias)
        if user_id is not None:
            request.state.atlas_principal = AuthenticatedPrincipal(
                user_id=user_id,
                identity_provider="test",
                subject=f"subject-{alias}",
            )
        return await call_next(request)

    return app, workspace_id, users


def binance_request(environment="production"):
    label = "Binance Spot Testnet" if environment == "testnet" else "Binance Spot"
    return {
        "exchange": "binance_spot",
        "environment": environment,
        "label": label,
        "api_key": "binance-public-key-123",
        "api_secret": "test-secret-0000000000000000",
        "binance_key_type": "hmac",
    }


def bitget_request():
    return {
        "exchange": "bitget_uta",
        "label": "Bitget UTA",
        "api_key": "bitget-account-read-key-123",
        "api_secret": "test-secret-0000000000000000",
        "api_passphrase": "test-passphrase-000000000000",
        "trade_api_key": "bitget-trade-key-123",
        "trade_api_secret": "test-secret-0000000000000000",
        "trade_api_passphrase": "test-passphrase-000000000000",
    }


def test_binance_connection_encrypts_credentials_and_reads_spot_account(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceReadOnlyClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        assert client.get(path).status_code == 401

        response = client.post(path, headers={"x-test-user": "owner"}, json=binance_request())
        assert response.status_code == 201, response.text
        linked = response.json()

        assert linked["exchange"] == "binance_spot"
        assert linked["api_key_hint"] == "-123"
        assert "api_key" not in linked
        assert "api_secret" not in linked
        assert "trade_api_key" not in linked
        assert "trade_api_secret" not in linked
        assert "binance-public-key-123" not in response.text
        assert "test-secret-0000000000000000" not in response.text

        with app.state.session_factory() as db:
            record = db.get(StoredExchangeConnection, UUID(linked["id"]))
            assert record is not None
            assert record.credential_ciphertext is not None
            assert "binance-public-key-123" not in record.credential_ciphertext
            assert "test-secret-0000000000000000" not in record.credential_ciphertext
            credentials = decrypt_credentials(
                record.credential_ciphertext,
                key=bytes.fromhex(ENCRYPTION_KEY),
                workspace_id=workspace_id,
                connection_id=record.id,
                exchange=record.exchange,
            )
            assert credentials == {
                "api_key": "binance-public-key-123",
                "api_secret": "test-secret-0000000000000000",
                "api_key_type": "hmac",
                "api_environment": "production",
            }

        snapshot = client.post(
            f"{path}/{linked['id']}/account",
            headers={"x-test-user": "owner"},
        )
        assert snapshot.status_code == 200, snapshot.text
        account = snapshot.json()["account"]
        assert account["account_scope"] == "Binance Spot"
        assert account["risk_valuation"]["status"] == "unavailable"
        assert account["risk_valuation"]["reason_code"] == "testnet_valuation_only"
        assert account["assets"] == [
            {"asset": "BTC", "available": "0.125", "locked": "0.025", "total": "0.150"},
            {"asset": "USDT", "available": "1200.00", "locked": "0", "total": "1200.00"},
        ]
        assert account["open_orders"][0]["status"] == "PARTIALLY_FILLED"
        assert len(snapshot.json()["snapshot_hash"]) == 64
        with app.state.session_factory() as db:
            persisted = db.scalars(
                select(StoredExchangeAccountSnapshot).where(
                    StoredExchangeAccountSnapshot.connection_id == UUID(linked["id"])
                )
            ).all()
            assert len(persisted) == 1
            assert persisted[0].payload["assets"] == account["assets"]
            assert persisted[0].content_hash == snapshot.json()["snapshot_hash"]
            assert "test-secret-0000000000000000" not in str(persisted[0].payload)

        history = client.get(
            f"{path}/{linked['id']}/snapshots",
            headers={"x-test-user": "owner"},
        )
        assert history.status_code == 200, history.text
        history_rows = history.json()["snapshots"]
        assert len(history_rows) == 1
        assert history_rows[0]["id"] == snapshot.json()["snapshot_id"]
        assert history_rows[0]["account"]["assets"] == account["assets"]

        activity = client.get(
            f"{path}/{linked['id']}/activity?symbol=BTCUSDT&limit=20",
            headers={"x-test-user": "owner"},
        )
        assert activity.status_code == 200, activity.text
        assert activity.json()["fills"][0]["trade_id"] == "5001"
        assert activity.json()["fills"][0]["fee_asset"] == "BTC"

        deleted = client.delete(
            f"{path}/{linked['id']}",
            headers={"x-test-user": "owner"},
        )
        assert deleted.status_code == 204
        with app.state.session_factory() as db:
            assert db.get(StoredExchangeConnection, UUID(linked["id"])) is None

        missing = client.post(
            f"{path}/{linked['id']}/account",
            headers={"x-test-user": "owner"},
        )
        assert missing.status_code == 404


class FakeBinanceUnpriceableAccountClient(FakeBinanceReadOnlyClient):
    def fetch_account(self):
        account = super().fetch_account()
        account["balances"].append({
            "asset": "UNPRICED",
            "free": "1",
            "locked": "0",
        })
        return account

    def fetch_spot_price_snapshot(self, symbols):
        self.calls.append(("spot_price_snapshot", tuple(symbols)))
        return BinanceSpotPriceSnapshot(
            environment=self.environment,
            retrieved_at=datetime.now(UTC) - timedelta(seconds=2),
            prices=(("BTCUSDT", Decimal("60000")),),
        )


def test_testnet_account_snapshot_records_unavailable_valuation_for_unpriced_asset(
    tmp_path,
    monkeypatch,
):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(
        exchange_connections,
        "BinanceSpotClient",
        FakeBinanceUnpriceableAccountClient,
    )
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        created = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=binance_request(environment="testnet"),
        )
        assert created.status_code == 201, created.text

        refreshed = client.post(
            f"{path}/{created.json()['id']}/account",
            headers={"x-test-user": "owner"},
        )
        assert refreshed.status_code == 200, refreshed.text
        valuation = refreshed.json()["account"]["risk_valuation"]
        assert valuation["status"] == "unavailable"
        assert valuation["reason_code"] == "account_valuation_rejected"
        assert "total_equity" not in valuation
        with app.state.session_factory() as db:
            saved = db.scalars(
                select(StoredExchangeAccountSnapshot).where(
                    StoredExchangeAccountSnapshot.connection_id == UUID(created.json()["id"])
                )
            ).one()
            assert saved.payload["risk_valuation"] == valuation


class FakeBitgetManagementOnlyClient(FakeBitgetUTAClient):
    def __init__(self, api_key, *args, **kwargs):
        super().__init__(api_key, *args, **kwargs)
    def verify_spot_trading_permissions(self):
        raise exchange_connections.BitgetReadOnlyError("Bitget trade permission requires a trade-only read/write key")


def test_bitget_connection_rejects_management_only_keys(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(
        exchange_connections, "BitgetUTAClient",
        FakeBitgetManagementOnlyClient,
    )
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        response = client.post(path, headers={"x-test-user": "owner"}, json=bitget_request())
        assert response.status_code == 403, response.text
        assert "trade permission" in response.text


def test_bitget_trade_read_scope_enables_spot_orders_and_fills_only(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(exchange_connections, "BitgetUTAClient", FakeBitgetUTAClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        response = client.post(path, headers={"x-test-user": "owner"}, json=bitget_request())
        assert response.status_code == 201, response.text
        connection = response.json()
        assert connection["permission_summary"]["trade_key"]["spot_trading"] is True
        assert connection["permission_summary"]["account_key"]["account_read"] is True
        assert connection["permission_summary"]["same_account"] is True
        assert connection["environment"] == "production"
        assert connection["permission_summary"]["environment"] == "production"

        activity = client.get(
            f"{path}/{connection['id']}/activity?symbol=BTCUSDT&limit=10",
            headers={"x-test-user": "owner"},
        )
        assert activity.status_code == 200, activity.text
        payload = activity.json()
        assert payload["orders"][0]["order_id"] == "bg-order-1"
        assert payload["fills"][0]["trade_id"] == "bg-fill-1"
        assert payload["exchange"] == "bitget_uta"


def test_bitget_demo_environment_is_bound_and_reported_separately(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    FakeBitgetUTAClient.instances = []
    monkeypatch.setattr(exchange_connections, "BitgetUTAClient", FakeBitgetUTAClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"
    body = bitget_request()
    body["environment"] = "demo"

    with TestClient(app) as client:
        response = client.post(path, headers={"x-test-user": "owner"}, json=body)
        assert response.status_code == 201, response.text
        connection = response.json()
        assert connection["environment"] == "demo"
        assert connection["permission_summary"]["environment"] == "demo"

        refreshed = client.post(
            f"{path}/{connection['id']}/account",
            headers={"x-test-user": "owner"},
        )
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["account"]["environment"] == "demo"
        assert refreshed.json()["account"]["account_scope"] == "Bitget UTA Demo"

        activity = client.get(
            f"{path}/{connection['id']}/activity?symbol=BTCUSDT&limit=10",
            headers={"x-test-user": "owner"},
        )
        assert activity.status_code == 200, activity.text
        assert activity.json()["environment"] == "demo"

    assert len(FakeBitgetUTAClient.instances) >= 2
    assert all(client.environment == "demo" for client in FakeBitgetUTAClient.instances)


def test_bitget_demo_and_production_environment_fingerprints_are_separate(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(exchange_connections, "BitgetUTAClient", FakeBitgetUTAClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"
    production = bitget_request()
    demo = bitget_request()
    demo["environment"] = "demo"

    with TestClient(app) as client:
        production_response = client.post(
            path, headers={"x-test-user": "owner"}, json=production
        )
        demo_response = client.post(
            path, headers={"x-test-user": "owner"}, json=demo
        )

    assert production_response.status_code == 201, production_response.text
    assert demo_response.status_code == 201, demo_response.text
    assert production_response.json()["id"] != demo_response.json()["id"]
    assert production_response.json()["environment"] == "production"
    assert demo_response.json()["environment"] == "demo"


def test_exchange_connections_are_limited_to_workspace_owners_and_admins(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(
        tmp_path,
        members=(("viewer", WorkspaceRole.VIEWER), ("researcher", WorkspaceRole.RESEARCHER)),
    )
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceReadOnlyClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        assert client.get(path, headers={"x-test-user": "viewer"}).status_code == 403
        assert client.post(path, headers={"x-test-user": "researcher"}, json=binance_request()).status_code == 403
        assert client.post(path, headers={"x-test-user": "owner"}, json=binance_request()).status_code == 201


def test_exchange_connection_cannot_be_read_from_another_workspace(tmp_path, monkeypatch):
    app, workspace_id, users = build_app(tmp_path)
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceReadOnlyClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        created = client.post(path, headers={"x-test-user": "owner"}, json=binance_request())
        assert created.status_code == 201
        connection_id = created.json()["id"]

        other_workspace_id = UUID("12345678-1234-5678-1234-567812345678")
        other_path = f"/api/v1/workspaces/{other_workspace_id}/exchange-connections/{connection_id}/account"
        assert client.post(other_path, headers={"x-test-user": "owner"}).status_code == 404


def test_reconnecting_after_permission_change_replaces_ciphertext_only_after_reverification(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceReadOnlyClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"
    with TestClient(app) as client:
        created = client.post(path, headers={"x-test-user": "owner"}, json=binance_request())
        assert created.status_code == 201
        connection = created.json()
        with app.state.session_factory() as db:
            row = db.get(StoredExchangeConnection, UUID(connection["id"]))
            assert row is not None
            row.status = "permission_changed"
            row.credential_ciphertext = None
            db.commit()

        reconnected = client.post(path, headers={"x-test-user": "owner"}, json=binance_request())
        assert reconnected.status_code == 201, reconnected.text
        assert reconnected.json()["id"] == connection["id"]
        with app.state.session_factory() as db:
            row = db.get(StoredExchangeConnection, UUID(connection["id"]))
            assert row is not None
            assert row.status == "connected"
            assert row.credential_ciphertext is not None


def test_exchange_connection_api_rejects_bitget_trade_key_without_passphrase(tmp_path):
    app, workspace_id, _ = build_app(tmp_path)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"
    with TestClient(app) as client:
        body = bitget_request()
        body.pop("trade_api_passphrase")
        response = client.post(path, headers={"x-test-user": "owner"}, json=body)
        assert response.status_code == 422


class FakeBitgetDifferentAccountClient(FakeBitgetUTAClient):
    def verify_spot_trading_permissions(self):
        report = super().verify_spot_trading_permissions()
        report["user_id"] = "different-bitget-account"
        return report


def test_bitget_connection_rejects_account_and_trade_keys_from_different_accounts(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(exchange_connections, "BitgetUTAClient", FakeBitgetDifferentAccountClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"
    with TestClient(app) as client:
        response = client.post(path, headers={"x-test-user": "owner"}, json=bitget_request())
        assert response.status_code == 403, response.text
        assert "same account" in response.text


def test_binance_testnet_connection_uses_and_persists_testnet_environment(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    FakeBinanceReadOnlyClient.instances = []
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceReadOnlyClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        response = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=binance_request(environment="testnet"),
        )
        assert response.status_code == 201, response.text
        linked = response.json()

        assert linked["exchange"] == "binance_spot"
        assert linked["environment"] == "testnet"
        assert linked["label"] == "Binance Spot Testnet"
        assert linked["permission_summary"]["environment"] == "testnet"
        assert linked["permission_summary"]["verification_method"] == "signed_spot_account_canTrade"
        assert linked["permission_summary"]["spot_trading_verified"] is False
        assert linked["permission_summary"]["account_spot_trading_enabled"] is True
        assert linked["permission_summary"]["key_trade_permission_verified"] is False
        assert FakeBinanceReadOnlyClient.instances[0].environment == "testnet"
        assert "testnet_account_capability" in FakeBinanceReadOnlyClient.instances[0].calls
        assert "permissions" not in FakeBinanceReadOnlyClient.instances[0].calls

        with app.state.session_factory() as db:
            record = db.get(StoredExchangeConnection, UUID(linked["id"]))
            assert record is not None
            credentials = decrypt_credentials(
                record.credential_ciphertext,
                key=bytes.fromhex(ENCRYPTION_KEY),
                workspace_id=workspace_id,
                connection_id=record.id,
                exchange=record.exchange,
            )
            assert credentials["api_environment"] == "testnet"
            assert record.permission_summary["environment"] == "testnet"

        refreshed = client.post(
            f"{path}/{linked['id']}/account",
            headers={"x-test-user": "owner"},
        )
        assert refreshed.status_code == 200, refreshed.text
        account = refreshed.json()["account"]
        assert account["environment"] == "testnet"
        assert account["account_scope"] == "Binance Spot Testnet"
        assert refreshed.json()["connection"]["environment"] == "testnet"
        valuation = account["risk_valuation"]
        assert valuation["status"] == "available"
        assert valuation["environment"] == "testnet"
        assert valuation["total_equity"] == "10200.000"
        assert valuation["available_quote_balance"] == "1200.00"
        assert valuation["gross_exposure"] == "9000.000"
        assert valuation["prices"] == {"BTCUSDT": "60000"}
        assert valuation["daily_history"]["status"] == "not_established"
        assert "_raw_account" not in account
        assert "_account_observed_at" not in account
        assert valuation["account_connection_id"] == linked["id"]
        assert "account_credential_fingerprint" not in valuation
        assert valuation["account_observed_at"]
        assert "api_secret" not in str(valuation)
        with app.state.session_factory() as db:
            persisted = db.scalars(
                select(StoredExchangeAccountSnapshot).where(
                    StoredExchangeAccountSnapshot.connection_id == UUID(linked["id"])
                )
            ).all()
            assert len(persisted) == 1
            saved_valuation = persisted[0].payload["risk_valuation"]
            assert {key: value for key, value in saved_valuation.items()
                    if key != "account_credential_fingerprint"} == valuation
            connection_record = db.get(StoredExchangeConnection, UUID(linked["id"]))
            assert connection_record is not None
            assert (
                saved_valuation["account_credential_fingerprint"]
                == connection_record.credential_fingerprint
            )
            assert persisted[0].content_hash == refreshed.json()["snapshot_hash"]

        activity = client.get(
            f"{path}/{linked['id']}/activity?symbol=BTCUSDT&limit=20",
            headers={"x-test-user": "owner"},
        )
        assert activity.status_code == 200, activity.text
        assert activity.json()["environment"] == "testnet"
        assert activity.json()["coverage"]["status"] == "complete"
        assert activity.json()["coverage"]["complete"] is True
        assert activity.json()["coverage"]["orders_complete"] is True
        assert activity.json()["coverage"]["fills_complete"] is True
        assert activity.json()["orders"][0]["order_id"] == "1001"

        listed_snapshots = client.get(
            f"{path}/{linked['id']}/snapshots",
            headers={"x-test-user": "owner"},
        )
        assert listed_snapshots.status_code == 200, listed_snapshots.text
        public_valuation = listed_snapshots.json()["snapshots"][0]["account"]["risk_valuation"]
        assert public_valuation["status"] == "available"
        assert "account_credential_fingerprint" not in public_valuation


def test_binance_testnet_and_production_credentials_are_fingerprinted_separately(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceReadOnlyClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        testnet = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=binance_request(environment="testnet"),
        )
        production = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=binance_request(environment="production"),
        )

        assert testnet.status_code == 201, testnet.text
        assert production.status_code == 201, production.text
        assert testnet.json()["id"] != production.json()["id"]
        assert testnet.json()["environment"] == "testnet"
        assert production.json()["environment"] == "production"


def test_bitget_rejects_testnet_environment(tmp_path):
    app, workspace_id, _ = build_app(tmp_path)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"
    body = bitget_request()
    body["environment"] = "testnet"

    with TestClient(app) as client:
        response = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=body,
        )
        assert response.status_code == 422, response.text

def test_binance_testnet_key_verification_uses_non_executing_order_test(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    FakeBinanceReadOnlyClient.instances = []
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceReadOnlyClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        created = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=binance_request(environment="testnet"),
        )
        assert created.status_code == 201, created.text
        connection_id = created.json()["id"]
        assert created.json()["permission_summary"]["key_trade_permission_verified"] is False

        result = client.post(
            f"{path}/{connection_id}/verify-trading",
            headers={"x-test-user": "owner"},
        )
        assert result.status_code == 200, result.text
        payload = result.json()
        assert payload["connection"]["environment"] == "testnet"
        assert payload["connection"]["permission_summary"]["spot_trading_verified"] is True
        assert payload["connection"]["permission_summary"]["key_trade_permission_verified"] is True
        assert payload["validation"]["validated"] is True
        assert payload["validation"]["matching_engine_submission"] is False
        assert payload["validation"]["symbol"] == "BTCUSDT"
        assert payload["validation"]["quote_order_qty"] == "10"
        assert "not sent to the matching engine" in payload["validation"]["note"]
        assert ("non_executing_order_test", "BTCUSDT", "10") in FakeBinanceReadOnlyClient.instances[-1].calls


def test_binance_production_connection_cannot_call_testnet_key_verification(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceReadOnlyClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        created = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=binance_request(environment="production"),
        )
        assert created.status_code == 201, created.text
        result = client.post(
            f"{path}/{created.json()['id']}/verify-trading",
            headers={"x-test-user": "owner"},
        )
        assert result.status_code == 409




class FakeBinanceTestnetReadOnlyOrderKey(FakeBinanceReadOnlyClient):
    def test_spot_order_permission(self, *, symbol="BTCUSDT", quote_order_qty="10"):
        self.calls.append(("non_executing_order_test_rejected", symbol, quote_order_qty))
        raise exchange_connections.BinanceReadOnlyError(
            "Binance rejected the order request (error code -2015)"
        )


def test_binance_testnet_key_without_order_write_scope_stays_unverified(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    monkeypatch.setattr(
        exchange_connections,
        "BinanceSpotClient",
        FakeBinanceTestnetReadOnlyOrderKey,
    )
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"

    with TestClient(app) as client:
        created = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=binance_request(environment="testnet"),
        )
        assert created.status_code == 201, created.text
        connection_id = created.json()["id"]

        rejected = client.post(
            f"{path}/{connection_id}/verify-trading",
            headers={"x-test-user": "owner"},
        )
        assert rejected.status_code == 403, rejected.text
        assert rejected.json()["detail"]["code"] == "exchange_permissions_rejected"

        listed = client.get(path, headers={"x-test-user": "owner"})
        assert listed.status_code == 200, listed.text
        connection = next(row for row in listed.json() if row["id"] == connection_id)
        assert connection["status"] == "connected"
        assert connection["permission_summary"]["account_spot_trading_enabled"] is True
        assert connection["permission_summary"]["spot_trading_verified"] is False
        assert connection["permission_summary"]["key_trade_permission_verified"] is False



def test_binance_environment_defaults_to_testnet_when_omitted(tmp_path, monkeypatch):
    app, workspace_id, _ = build_app(tmp_path)
    FakeBinanceReadOnlyClient.instances = []
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceReadOnlyClient)
    path = f"/api/v1/workspaces/{workspace_id}/exchange-connections"
    body = binance_request(environment="testnet")
    body.pop("environment")

    with TestClient(app) as client:
        response = client.post(
            path,
            headers={"x-test-user": "owner"},
            json=body,
        )
        assert response.status_code == 201, response.text
        assert response.json()["environment"] == "testnet"
        assert response.json()["permission_summary"]["environment"] == "testnet"
        assert FakeBinanceReadOnlyClient.instances[-1].environment == "testnet"


