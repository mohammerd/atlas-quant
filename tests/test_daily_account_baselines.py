from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from atlas_quant.api import daily_account_baselines, exchange_connections
from atlas_quant.api.exchange_credential_vault import credential_fingerprint, encrypt_credentials
from atlas_quant.api.main import create_app
from atlas_quant.api.models import (
    Base,
    StoredDailyAccountBaseline,
    StoredExchangeAccountSnapshot,
    StoredExchangeConnection,
    User,
)
from atlas_quant.api.settings import Settings
from atlas_quant.api.workspaces import create_workspace
from atlas_quant.execution.binance_readonly import BinanceSpotClient, BinanceSpotPriceSnapshot


ENCRYPTION_KEY = "42" * 32
CRON_SECRET = "test-cron-secret-with-at-least-thirty-two-bytes"
BASELINE_AT = datetime(2026, 12, 29, 0, 2, tzinfo=UTC)


class FrozenDateTime(datetime):
    current = BASELINE_AT

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return cls.current.replace(tzinfo=None)
        return cls.current.astimezone(tz)


class FakeBinanceBaselineClient(BinanceSpotClient):
    observed_at = BASELINE_AT
    unpriceable = False
    symbol_universe_unavailable = False

    def __init__(self, *args, **kwargs):
        self._environment = kwargs.get("environment", "production")
        self.calls = []

    @property
    def environment(self):
        return self._environment

    def sync_server_time(self):
        self.calls.append("server_time")
        return {"serverTime": int(self.observed_at.timestamp() * 1000)}

    def verify_spot_testnet_access(self):
        self.calls.append("testnet_access")
        assert self.environment == "testnet"
        return {
            "reading": True,
            "account_spot_trading_enabled": True,
            "spot_trading": False,
            "spot_trading_verified": False,
            "key_trade_permission_verified": False,
            "verification_method": "signed_spot_account_canTrade",
            "signature_type": "hmac",
            "withdrawals": False,
            "transfers": False,
        }

    def fetch_account(self):
        self.calls.append("account")
        balances = [
            {"asset": "BTC", "free": "0.125", "locked": "0.025"},
            {"asset": "USDT", "free": "1200.00", "locked": "0"},
        ]
        if self.unpriceable:
            balances.append({"asset": "UNKNOWN", "free": "1", "locked": "0"})
        return {
            "accountType": "SPOT",
            "canTrade": True,
            "permissions": ["SPOT"],
            "balances": balances,
        }

    def fetch_open_orders(self, symbol=None):
        self.calls.append(("open_orders", symbol))
        return []

    def fetch_spot_symbol_universe(self):
        self.calls.append("symbol_universe")
        if self.symbol_universe_unavailable:
            raise daily_account_baselines.BinanceReadOnlyError("symbol registry unavailable")
        return {
            "BTCUSDT": ("BTC", "USDT"),
            "ETHUSDT": ("ETH", "USDT"),
        }

    def fetch_spot_price_snapshot(self, symbols):
        self.calls.append(("prices", tuple(symbols)))
        FrozenDateTime.current = self.observed_at + timedelta(seconds=2)
        prices = tuple(
            (symbol, Decimal("60000") if symbol == "BTCUSDT" else Decimal("1"))
            for symbol in symbols
            if not self.unpriceable or symbol != "UNKNOWNUSDT"
        )
        return BinanceSpotPriceSnapshot(
            environment=self.environment,
            retrieved_at=self.observed_at + timedelta(seconds=1),
            prices=prices,
        )


def build_app(tmp_path, *, cron_secret=CRON_SECRET):
    tmp_path.mkdir(parents=True, exist_ok=True)
    engine_url = f"sqlite+pysqlite:///{(tmp_path / 'daily-baselines.sqlite3').as_posix()}"
    app = create_app(
        Settings(
            environment="test",
            database_url=engine_url,
            exchange_encryption_key=ENCRYPTION_KEY,
            cron_secret=cron_secret,
        )
    )
    Base.metadata.create_all(app.state.database_engine)

    credentials = {
        "api_key": "binance-testnet-public-key",
        "api_secret": "binance-testnet-private-secret",
        "api_key_type": "hmac",
        "api_environment": "testnet",
    }
    key = bytes.fromhex(ENCRYPTION_KEY)
    with app.state.session_factory() as db:
        owner = User(email="owner@example.test", display_name="Owner")
        db.add(owner)
        db.flush()
        workspace = create_workspace(db, owner_user_id=owner.id, name="Baseline workspace")
        connection_id = uuid4()
        fingerprint = credential_fingerprint(
            f"binance_spot|testnet|{credentials['api_key']}|",
            key,
        )
        record = StoredExchangeConnection(
            id=connection_id,
            workspace_id=workspace.id,
            created_by_user_id=owner.id,
            exchange="binance_spot",
            label="Binance Spot Testnet",
            api_key_hint=credentials["api_key"][-4:],
            credential_fingerprint=fingerprint,
            credential_ciphertext=encrypt_credentials(
                credentials,
                key=key,
                workspace_id=workspace.id,
                connection_id=connection_id,
                exchange="binance_spot",
                version=1,
            ),
            credential_key_version=1,
            permission_summary={"environment": "testnet"},
            status="connected",
            last_synced_at=BASELINE_AT,
        )
        db.add(record)
        db.commit()
        workspace_id = workspace.id

    return app, workspace_id, connection_id


def cron_headers():
    return {"authorization": f"Bearer {CRON_SECRET}"}


def test_daily_baseline_requires_configured_secret_and_exact_schedule(tmp_path, monkeypatch):
    app, _, _ = build_app(tmp_path)
    with pytest.raises(ValueError, match="at least 32 characters"):
        Settings(cron_secret="too-short")
    monkeypatch.setattr(daily_account_baselines, "_utc_now", lambda: BASELINE_AT + timedelta(minutes=2))

    with TestClient(app) as client:
        no_auth = client.get("/api/cron/daily-account-baselines")
        assert no_auth.status_code == 401
        wrong_token = client.get(
            "/api/cron/daily-account-baselines",
            headers={"authorization": "Bearer wrong-scheduler-token"},
        )
        assert wrong_token.status_code == 401

    missing_secret_app, _, _ = build_app(tmp_path / "missing-secret", cron_secret=None)
    with TestClient(missing_secret_app) as client:
        response = client.get(
            "/api/cron/daily-account-baselines",
            headers=cron_headers(),
        )
        assert response.status_code == 503


def test_scheduled_capture_persists_one_credential_bound_utc_baseline(tmp_path, monkeypatch):
    app, workspace_id, connection_id = build_app(tmp_path)
    FakeBinanceBaselineClient.observed_at = BASELINE_AT
    FrozenDateTime.current = BASELINE_AT
    FakeBinanceBaselineClient.unpriceable = False
    FakeBinanceBaselineClient.symbol_universe_unavailable = False
    monkeypatch.setattr(exchange_connections, "datetime", FrozenDateTime)
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceBaselineClient)
    monkeypatch.setattr(daily_account_baselines, "_utc_now", lambda: BASELINE_AT + timedelta(minutes=2))

    with TestClient(app) as client:
        response = client.get("/api/cron/daily-account-baselines", headers=cron_headers())
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["baseline_created"] == 1
        assert body["valuation_unavailable"] == 0
        assert body["daily_loss_status"] == "not_established"
        assert body["activity_coverage_status"] == "not_established"
        assert "binance-testnet-private-secret" not in response.text

        second = client.get("/api/cron/daily-account-baselines", headers=cron_headers())
        assert second.status_code == 200, second.text
        assert second.json()["already_captured"] == 1
        assert second.json()["baseline_created"] == 0

    with app.state.session_factory() as db:
        baseline = db.scalars(
            select(StoredDailyAccountBaseline).where(
                StoredDailyAccountBaseline.connection_id == connection_id
            )
        ).one()
        snapshot = db.get(StoredExchangeAccountSnapshot, baseline.source_snapshot_id)
        connection = db.get(StoredExchangeConnection, connection_id)
        assert snapshot is not None
        assert connection is not None
        assert baseline.workspace_id == workspace_id
        assert baseline.utc_date.isoformat() == "2026-12-29"
        assert baseline.baseline_at == (
            BASELINE_AT + timedelta(seconds=2)
        ).replace(tzinfo=None)
        assert baseline.total_equity == "10200.000"
        assert baseline.gross_exposure == "9000.000"
        assert baseline.credential_fingerprint == connection.credential_fingerprint
        assert baseline.source_snapshot_hash == snapshot.content_hash
        assert len(baseline.content_hash) == 64
        assert snapshot.payload["capture_kind"] == "scheduled_utc_daily_baseline"
        assert snapshot.payload["spot_symbol_universe"] == [
            {"symbol": "BTCUSDT", "base_asset": "BTC", "quote_asset": "USDT"},
            {"symbol": "ETHUSDT", "base_asset": "ETH", "quote_asset": "USDT"},
        ]
        assert snapshot.payload["risk_valuation"]["total_equity"] == "10200.000"
        assert snapshot.payload["risk_valuation"]["valuation_checked_at"] == (
            BASELINE_AT + timedelta(seconds=2)
        ).isoformat()
        assert (
            snapshot.payload["risk_valuation"]["account_credential_fingerprint"]
            == connection.credential_fingerprint
        )


def test_daily_baseline_is_unavailable_when_symbol_universe_cannot_be_captured(
    tmp_path, monkeypatch
):
    app, _, connection_id = build_app(tmp_path)
    FakeBinanceBaselineClient.observed_at = BASELINE_AT
    FakeBinanceBaselineClient.unpriceable = False
    FakeBinanceBaselineClient.symbol_universe_unavailable = True
    FrozenDateTime.current = BASELINE_AT
    monkeypatch.setattr(exchange_connections, "datetime", FrozenDateTime)
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceBaselineClient)
    monkeypatch.setattr(
        daily_account_baselines,
        "_utc_now",
        lambda: BASELINE_AT + timedelta(minutes=2),
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/cron/daily-account-baselines",
            headers=cron_headers(),
        )
        assert response.status_code == 200, response.text
        assert response.json()["baseline_created"] == 0
        assert response.json()["valuation_unavailable"] == 1

    with app.state.session_factory() as db:
        assert db.scalars(
            select(StoredDailyAccountBaseline).where(
                StoredDailyAccountBaseline.connection_id == connection_id
            )
        ).all() == []
        snapshot = db.scalars(
            select(StoredExchangeAccountSnapshot).where(
                StoredExchangeAccountSnapshot.connection_id == connection_id
            )
        ).one()
        assert snapshot.payload["risk_valuation"]["status"] == "unavailable"
        assert snapshot.payload["risk_valuation"]["reason_code"] == "spot_symbol_universe_unavailable"
        assert snapshot.payload["spot_symbol_universe"] == []
    FakeBinanceBaselineClient.symbol_universe_unavailable = False


def test_baseline_window_miss_never_uses_a_midday_snapshot(tmp_path, monkeypatch):
    app, _, connection_id = build_app(tmp_path)
    FakeBinanceBaselineClient.observed_at = BASELINE_AT
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceBaselineClient)
    monkeypatch.setattr(
        daily_account_baselines,
        "_utc_now",
        lambda: BASELINE_AT + timedelta(minutes=6),
    )

    with TestClient(app) as client:
        response = client.get("/api/cron/daily-account-baselines", headers=cron_headers())
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "daily_baseline_window_closed"

    with app.state.session_factory() as db:
        assert db.scalars(
            select(StoredDailyAccountBaseline).where(
                StoredDailyAccountBaseline.connection_id == connection_id
            )
        ).all() == []
        assert db.scalars(
            select(StoredExchangeAccountSnapshot).where(
                StoredExchangeAccountSnapshot.connection_id == connection_id
            )
        ).all() == []


def test_unpriceable_balance_persists_unavailable_snapshot_without_baseline(tmp_path, monkeypatch):
    app, _, connection_id = build_app(tmp_path)
    FakeBinanceBaselineClient.observed_at = BASELINE_AT
    FrozenDateTime.current = BASELINE_AT
    FakeBinanceBaselineClient.unpriceable = True
    monkeypatch.setattr(exchange_connections, "datetime", FrozenDateTime)
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceBaselineClient)
    monkeypatch.setattr(daily_account_baselines, "_utc_now", lambda: BASELINE_AT + timedelta(minutes=2))

    with TestClient(app) as client:
        response = client.get("/api/cron/daily-account-baselines", headers=cron_headers())
        assert response.status_code == 200, response.text
        assert response.json()["valuation_unavailable"] == 1
        assert response.json()["baseline_created"] == 0

    with app.state.session_factory() as db:
        snapshots = db.scalars(
            select(StoredExchangeAccountSnapshot).where(
                StoredExchangeAccountSnapshot.connection_id == connection_id
            )
        ).all()
        baselines = db.scalars(
            select(StoredDailyAccountBaseline).where(
                StoredDailyAccountBaseline.connection_id == connection_id
            )
        ).all()
        assert len(snapshots) == 1
        assert snapshots[0].payload["risk_valuation"]["status"] == "unavailable"
        assert (
            snapshots[0].payload["risk_valuation"]["reason_code"]
            == "account_valuation_rejected"
        )
        assert baselines == []



def test_late_signed_account_observation_does_not_create_daily_baseline(tmp_path, monkeypatch):
    app, _, connection_id = build_app(tmp_path)
    FakeBinanceBaselineClient.observed_at = BASELINE_AT + timedelta(minutes=5, seconds=1)
    FrozenDateTime.current = FakeBinanceBaselineClient.observed_at
    FakeBinanceBaselineClient.unpriceable = False
    monkeypatch.setattr(exchange_connections, "datetime", FrozenDateTime)
    monkeypatch.setattr(exchange_connections, "BinanceSpotClient", FakeBinanceBaselineClient)
    monkeypatch.setattr(
        daily_account_baselines,
        "_utc_now",
        lambda: BASELINE_AT + timedelta(minutes=2),
    )

    with TestClient(app) as client:
        response = client.get("/api/cron/daily-account-baselines", headers=cron_headers())
        assert response.status_code == 200, response.text
        assert response.json()["valuation_unavailable"] == 1
        assert response.json()["baseline_created"] == 0

    with app.state.session_factory() as db:
        snapshot = db.scalars(
            select(StoredExchangeAccountSnapshot).where(
                StoredExchangeAccountSnapshot.connection_id == connection_id
            )
        ).one()
        assert snapshot.payload["risk_valuation"]["status"] == "unavailable"
        assert (
            snapshot.payload["risk_valuation"]["reason_code"]
            == "account_observation_outside_utc_baseline_window"
        )
        assert db.scalars(
            select(StoredDailyAccountBaseline).where(
                StoredDailyAccountBaseline.connection_id == connection_id
            )
        ).all() == []
