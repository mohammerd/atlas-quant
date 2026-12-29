from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from atlas_quant.api import execution_adapters
from atlas_quant.api.exchange_credential_vault import (
    credential_fingerprint,
    encrypt_credentials,
    parse_encryption_key,
)
from atlas_quant.api.models import Base, StoredExchangeConnection, User, Workspace
from atlas_quant.api.settings import Settings
from atlas_quant.execution.binance_adapter import BinanceSpotBrokerAdapter
from atlas_quant.execution.bitget_adapter import BitgetUTASpotBrokerAdapter


ENCRYPTION_KEY = "42" * 32
API_KEY = "testnet-api-key"
API_SECRET = "testnet-api-secret"


class FakeBinanceSpotClient:
    instances: list[FakeBinanceSpotClient] = []
    permission_result = {
        "validated": True,
        "matching_engine_submission": False,
    }
    account_result = {"account_spot_trading_enabled": True}

    def __init__(self, api_key, api_secret, *, key_type, environment):
        self.api_key = api_key
        self.api_secret = api_secret
        self.key_type = key_type
        self.environment = environment
        self.calls: list[str] = []
        self.__class__.instances.append(self)

    def sync_server_time(self):
        self.calls.append("sync_server_time")
        return {"serverTime": 1_800_000_000_000}

    def verify_spot_testnet_access(self):
        self.calls.append("verify_spot_testnet_access")
        return dict(self.account_result)

    def test_spot_order_permission(self, *, symbol, quote_order_qty):
        self.calls.append("test_spot_order_permission")
        assert symbol == "BTCUSDT"
        assert quote_order_qty == "10"
        return dict(self.permission_result)

    def place_spot_order(self, **kwargs):
        raise AssertionError("factory tests must not submit an exchange order")

    def fetch_order_by_client_id(self, **kwargs):
        raise AssertionError("factory tests must not query an exchange order")

    def cancel_order_by_client_id(self, **kwargs):
        raise AssertionError("factory tests must not cancel an exchange order")

    def fetch_my_trades(self, *args, **kwargs):
        raise AssertionError("factory tests must not request exchange fills")


def _connection(
    tmp_path,
    *,
    environment: str = "testnet",
    exchange: str = "binance_spot",
    verified: bool = True,
    status: str = "connected",
    revoked: bool = False,
    fingerprint_override: str | None = None,
):
    engine = create_engine(f"sqlite+pysqlite:///{(tmp_path / 'execution-adapters.db').as_posix()}")
    Base.metadata.create_all(engine)
    db = Session(engine)

    user = User(email=f"{uuid4()}@example.test", display_name="Test owner")
    db.add(user)
    db.flush()
    workspace = Workspace(name="Adapter factory test", created_by_user_id=user.id)
    db.add(workspace)
    db.flush()

    connection_id = uuid4()
    credentials = {
        "api_key": API_KEY,
        "api_secret": API_SECRET,
        "api_key_type": "hmac",
        "api_environment": environment,
    }
    key = parse_encryption_key(ENCRYPTION_KEY)
    ciphertext = encrypt_credentials(
        credentials,
        key=key,
        workspace_id=workspace.id,
        connection_id=connection_id,
        exchange=exchange,
    )
    summary = {
        "environment": "testnet",
        "key_trade_permission_verified": verified,
        "test_order_validation": {
            "validated": verified,
            "matching_engine_submission": False,
        },
    }
    connection = StoredExchangeConnection(
        id=connection_id,
        workspace_id=workspace.id,
        created_by_user_id=user.id,
        exchange=exchange,
        label="Binance test key",
        api_key_hint=API_KEY[-4:],
        credential_fingerprint=(
            fingerprint_override
            if fingerprint_override is not None
            else credential_fingerprint(API_KEY, key)
        ),
        credential_ciphertext=None if revoked else ciphertext,
        credential_key_version=1,
        permission_summary=summary,
        status="revoked" if revoked else status,
        revoked_at=datetime.now(UTC) if revoked else None,
    )
    db.add(connection)
    db.commit()

    settings = Settings(environment="test", exchange_encryption_key=ENCRYPTION_KEY)
    return db, settings, workspace.id, connection_id


@pytest.fixture(autouse=True)
def reset_fake_client():
    FakeBinanceSpotClient.instances.clear()
    FakeBinanceSpotClient.permission_result = {
        "validated": True,
        "matching_engine_submission": False,
    }
    FakeBinanceSpotClient.account_result = {"account_spot_trading_enabled": True}


def test_factory_returns_account_bound_testnet_adapter_and_rechecks_permissions(
    tmp_path, monkeypatch
):
    db, settings, workspace_id, connection_id = _connection(tmp_path)
    monkeypatch.setattr(execution_adapters, "BinanceSpotClient", FakeBinanceSpotClient)

    adapter = execution_adapters.build_binance_testnet_adapter(
        db,
        settings=settings,
        workspace_id=workspace_id,
        connection_id=connection_id,
    )

    assert isinstance(adapter, BinanceSpotBrokerAdapter)
    assert adapter.account_connection_id == str(connection_id)
    assert adapter.account_credential_fingerprint == credential_fingerprint(
        API_KEY, parse_encryption_key(ENCRYPTION_KEY)
    )
    client = FakeBinanceSpotClient.instances[0]
    assert (client.api_key, client.api_secret) == (API_KEY, API_SECRET)
    assert client.environment == "testnet"
    assert client.calls == [
        "sync_server_time",
        "verify_spot_testnet_access",
        "test_spot_order_permission",
    ]
    db.close()


def test_factory_rejects_production_credentials_even_with_stale_testnet_summary(
    tmp_path, monkeypatch
):
    db, settings, workspace_id, connection_id = _connection(
        tmp_path,
        environment="production",
    )
    monkeypatch.setattr(execution_adapters, "BinanceSpotClient", FakeBinanceSpotClient)

    with pytest.raises(HTTPException) as error:
        execution_adapters.build_binance_testnet_adapter(
            db,
            settings=settings,
            workspace_id=workspace_id,
            connection_id=connection_id,
        )

    assert error.value.status_code == 409
    assert FakeBinanceSpotClient.instances == []
    db.close()


def test_factory_requires_prior_non_executing_key_permission_verification(
    tmp_path, monkeypatch
):
    db, settings, workspace_id, connection_id = _connection(tmp_path, verified=False)
    monkeypatch.setattr(execution_adapters, "BinanceSpotClient", FakeBinanceSpotClient)

    with pytest.raises(HTTPException) as error:
        execution_adapters.build_binance_testnet_adapter(
            db,
            settings=settings,
            workspace_id=workspace_id,
            connection_id=connection_id,
        )

    assert error.value.status_code == 409
    assert FakeBinanceSpotClient.instances == []
    db.close()


def test_factory_rejects_a_changed_credential_fingerprint(tmp_path, monkeypatch):
    db, settings, workspace_id, connection_id = _connection(
        tmp_path,
        fingerprint_override="f" * 64,
    )
    monkeypatch.setattr(execution_adapters, "BinanceSpotClient", FakeBinanceSpotClient)

    with pytest.raises(HTTPException) as error:
        execution_adapters.build_binance_testnet_adapter(
            db,
            settings=settings,
            workspace_id=workspace_id,
            connection_id=connection_id,
        )

    assert error.value.status_code == 409
    assert FakeBinanceSpotClient.instances == []
    db.close()


def test_factory_rechecks_key_write_permission_before_returning_adapter(
    tmp_path, monkeypatch
):
    db, settings, workspace_id, connection_id = _connection(tmp_path)
    FakeBinanceSpotClient.permission_result = {
        "validated": False,
        "matching_engine_submission": False,
    }
    monkeypatch.setattr(execution_adapters, "BinanceSpotClient", FakeBinanceSpotClient)

    with pytest.raises(HTTPException) as error:
        execution_adapters.build_binance_testnet_adapter(
            db,
            settings=settings,
            workspace_id=workspace_id,
            connection_id=connection_id,
        )

    assert error.value.status_code == 403
    assert FakeBinanceSpotClient.instances[0].calls[-1] == "test_spot_order_permission"
    db.close()


def test_factory_rejects_wrong_provider_revoked_and_cross_workspace_connections(
    tmp_path, monkeypatch
):
    db, settings, workspace_id, connection_id = _connection(
        tmp_path,
        exchange="bitget_uta",
    )
    monkeypatch.setattr(execution_adapters, "BinanceSpotClient", FakeBinanceSpotClient)
    with pytest.raises(HTTPException) as provider_error:
        execution_adapters.build_binance_testnet_adapter(
            db,
            settings=settings,
            workspace_id=workspace_id,
            connection_id=connection_id,
        )
    assert provider_error.value.status_code == 409

    revoked_db, revoked_settings, revoked_workspace_id, revoked_connection_id = _connection(
        tmp_path,
        revoked=True,
    )
    with pytest.raises(HTTPException) as revoked_error:
        execution_adapters.build_binance_testnet_adapter(
            revoked_db,
            settings=revoked_settings,
            workspace_id=revoked_workspace_id,
            connection_id=revoked_connection_id,
        )
    assert revoked_error.value.status_code == 409

    with pytest.raises(HTTPException) as workspace_error:
        execution_adapters.build_binance_testnet_adapter(
            db,
            settings=settings,
            workspace_id=uuid4(),
            connection_id=connection_id,
        )
    assert workspace_error.value.status_code == 404
    assert FakeBinanceSpotClient.instances == []
    db.close()
    revoked_db.close()


BITGET_ACCOUNT_KEY = "bitget-account-demo-key"
BITGET_ACCOUNT_SECRET = "bitget-account-demo-secret"
BITGET_ACCOUNT_PASSPHRASE = "bitget-account-demo-passphrase"
BITGET_TRADE_KEY = "bitget-trade-demo-key"
BITGET_TRADE_SECRET = "bitget-trade-demo-secret"
BITGET_TRADE_PASSPHRASE = "bitget-trade-demo-passphrase"


class FakeBitgetUTAClient:
    instances: list[FakeBitgetUTAClient] = []
    account_uid = "same-bitget-demo-uid"
    settings_result = {"data": {"accountMode": "unified", "accountLevel": "UTA"}}

    def __init__(self, api_key, api_secret, passphrase, *, environment):
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.environment = environment
        self.calls: list[str] = []
        self.__class__.instances.append(self)

    def verify_account_read_permissions(self):
        self.calls.append("verify_account_read_permissions")
        return {
            "user_id": self.account_uid,
            "account_read": True,
            "ip_whitelist_configured": True,
            "withdraw_permission": False,
            "transfer_permission": False,
        }

    def verify_spot_trading_permissions(self):
        self.calls.append("verify_spot_trading_permissions")
        return {
            "user_id": self.account_uid,
            "spot_trading": True,
            "ip_whitelist_configured": True,
            "withdraw_permission": False,
            "transfer_permission": False,
            "management_write_scope": False,
        }

    def fetch_account_settings(self):
        self.calls.append("fetch_account_settings")
        return dict(self.settings_result)

    def place_spot_order(self, **kwargs):
        raise AssertionError("factory tests must not submit a Bitget order")


def _bitget_demo_connection(
    tmp_path,
    *,
    environment: str = "demo",
    status: str = "connected",
    revoked: bool = False,
    fingerprint_override: str | None = None,
    summary_override: dict[str, object] | None = None,
):
    tmp_path.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite+pysqlite:///{(tmp_path / 'bitget-demo-adapters.db').as_posix()}"
    )
    Base.metadata.create_all(engine)
    db = Session(engine)

    user = User(email=f"{uuid4()}@example.test", display_name="Test owner")
    db.add(user)
    db.flush()
    workspace = Workspace(name="Bitget Demo adapter test", created_by_user_id=user.id)
    db.add(workspace)
    db.flush()

    connection_id = uuid4()
    credentials = {
        "api_key": BITGET_ACCOUNT_KEY,
        "api_secret": BITGET_ACCOUNT_SECRET,
        "account_api_passphrase": BITGET_ACCOUNT_PASSPHRASE,
        "trade_api_key": BITGET_TRADE_KEY,
        "trade_api_secret": BITGET_TRADE_SECRET,
        "trade_api_passphrase": BITGET_TRADE_PASSPHRASE,
        "api_environment": environment,
    }
    key = parse_encryption_key(ENCRYPTION_KEY)
    ciphertext = encrypt_credentials(
        credentials,
        key=key,
        workspace_id=workspace.id,
        connection_id=connection_id,
        exchange="bitget_uta",
    )
    summary = {
        "environment": environment,
        "same_account": True,
        "account_key": {
            "account_read": True,
            "ip_whitelist_configured": True,
            "withdraw_permission": False,
            "transfer_permission": False,
        },
        "trade_key": {
            "spot_trading": True,
            "ip_whitelist_configured": True,
            "withdraw_permission": False,
            "transfer_permission": False,
            "management_write_scope": False,
        },
    }
    if summary_override is not None:
        summary = summary_override
    expected_fingerprint = credential_fingerprint(
        f"bitget_uta|{environment}|{BITGET_ACCOUNT_KEY}|{BITGET_TRADE_KEY}",
        key,
    )
    connection = StoredExchangeConnection(
        id=connection_id,
        workspace_id=workspace.id,
        created_by_user_id=user.id,
        exchange="bitget_uta",
        label="Bitget UTA Demo",
        api_key_hint=BITGET_ACCOUNT_KEY[-4:],
        credential_fingerprint=fingerprint_override or expected_fingerprint,
        credential_ciphertext=None if revoked else ciphertext,
        credential_key_version=1,
        permission_summary=summary,
        status="revoked" if revoked else status,
        revoked_at=datetime.now(UTC) if revoked else None,
    )
    db.add(connection)
    db.commit()

    settings = Settings(environment="test", exchange_encryption_key=ENCRYPTION_KEY)
    return db, settings, workspace.id, connection_id


def test_bitget_demo_factory_returns_trade_key_bound_adapter_and_rechecks_both_scopes(
    tmp_path, monkeypatch
):
    FakeBitgetUTAClient.account_uid = "same-bitget-demo-uid"
    db, settings, workspace_id, connection_id = _bitget_demo_connection(tmp_path)
    FakeBitgetUTAClient.instances.clear()
    monkeypatch.setattr(execution_adapters, "BitgetUTAClient", FakeBitgetUTAClient)

    adapter = execution_adapters.build_bitget_demo_adapter(
        db,
        settings=settings,
        workspace_id=workspace_id,
        connection_id=connection_id,
    )

    assert isinstance(adapter, BitgetUTASpotBrokerAdapter)
    assert adapter.account_connection_id == str(connection_id)
    assert adapter.account_credential_fingerprint
    assert len(FakeBitgetUTAClient.instances) == 2
    account_client, trading_client = FakeBitgetUTAClient.instances
    assert account_client.api_key == BITGET_ACCOUNT_KEY
    assert trading_client.api_key == BITGET_TRADE_KEY
    assert account_client.environment == trading_client.environment == "demo"
    assert account_client.calls == [
        "verify_account_read_permissions",
        "fetch_account_settings",
    ]
    assert trading_client.calls == ["verify_spot_trading_permissions"]
    db.close()


def test_bitget_demo_factory_rejects_production_credentials_and_legacy_scope_summary(
    tmp_path, monkeypatch
):
    db, settings, workspace_id, connection_id = _bitget_demo_connection(
        tmp_path,
        environment="production",
    )
    FakeBitgetUTAClient.instances.clear()
    monkeypatch.setattr(execution_adapters, "BitgetUTAClient", FakeBitgetUTAClient)

    with pytest.raises(HTTPException) as error:
        execution_adapters.build_bitget_demo_adapter(
            db,
            settings=settings,
            workspace_id=workspace_id,
            connection_id=connection_id,
        )

    assert error.value.status_code == 409
    assert FakeBitgetUTAClient.instances == []
    db.close()


def test_bitget_demo_factory_rejects_uid_mismatch_and_changed_fingerprint(
    tmp_path, monkeypatch
):
    FakeBitgetUTAClient.account_uid = "same-bitget-demo-uid"
    db, settings, workspace_id, connection_id = _bitget_demo_connection(tmp_path)
    FakeBitgetUTAClient.instances.clear()
    monkeypatch.setattr(execution_adapters, "BitgetUTAClient", FakeBitgetUTAClient)
    FakeBitgetUTAClient.account_uid = "mismatched-demo-uid"

    class MismatchedBitgetClient(FakeBitgetUTAClient):
        # Keep this scenario's clients separate from the base class fixture list.
        instances = []

        def verify_spot_trading_permissions(self):
            self.calls.append("verify_spot_trading_permissions")
            return {
                "user_id": "different-uid",
                "spot_trading": True,
                "ip_whitelist_configured": True,
                "withdraw_permission": False,
                "transfer_permission": False,
                "management_write_scope": False,
            }

    monkeypatch.setattr(execution_adapters, "BitgetUTAClient", MismatchedBitgetClient)
    with pytest.raises(HTTPException) as uid_error:
        execution_adapters.build_bitget_demo_adapter(
            db,
            settings=settings,
            workspace_id=workspace_id,
            connection_id=connection_id,
        )
    assert uid_error.value.status_code == 403

    db.close()
    FakeBitgetUTAClient.instances.clear()
    other_db, other_settings, other_workspace_id, other_connection_id = _bitget_demo_connection(
        tmp_path / "fingerprint",
        fingerprint_override="f" * 64,
    )
    monkeypatch.setattr(execution_adapters, "BitgetUTAClient", FakeBitgetUTAClient)
    with pytest.raises(HTTPException) as fingerprint_error:
        execution_adapters.build_bitget_demo_adapter(
            other_db,
            settings=other_settings,
            workspace_id=other_workspace_id,
            connection_id=other_connection_id,
        )
    assert fingerprint_error.value.status_code == 409
    assert FakeBitgetUTAClient.instances == []
    other_db.close()
