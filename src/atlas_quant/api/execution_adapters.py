"""Trusted host construction for account-bound Spot sandbox adapters.

Each factory decrypts credentials inside the API host, checks the immutable
account fingerprint, and re-verifies provider-specific write permissions before
returning a short-lived broker adapter. Production execution is deliberately
not supported by these factories.
"""
from __future__ import annotations

import hmac
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas_quant.api.exchange_credential_vault import (
    ExchangeCredentialEncryptionError,
    credential_fingerprint,
    decrypt_credentials,
    parse_encryption_key,
)
from atlas_quant.api.models import StoredExchangeConnection
from atlas_quant.api.settings import Settings
from atlas_quant.execution.binance_adapter import BinanceSpotBrokerAdapter
from atlas_quant.execution.binance_readonly import BinanceReadOnlyError, BinanceSpotClient
from atlas_quant.execution.bitget_adapter import BitgetUTASpotBrokerAdapter
from atlas_quant.execution.bitget_readonly import BitgetReadOnlyError, BitgetUTAClient


def build_binance_testnet_adapter(
    db: Session,
    *,
    settings: Settings,
    workspace_id: UUID,
    connection_id: UUID,
) -> BinanceSpotBrokerAdapter:
    """Build a broker adapter for one verified Binance Spot Testnet connection.

    This is an internal host function, not an HTTP route. Call it immediately
    before an operation and discard the adapter afterwards; every operation
    must reconstruct the adapter so account status, credential identity and
    Testnet write permission are checked again.
    """
    record = db.scalar(
        select(StoredExchangeConnection).where(
            StoredExchangeConnection.id == connection_id,
            StoredExchangeConnection.workspace_id == workspace_id,
        )
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Exchange connection not found")
    if record.exchange != "binance_spot":
        raise HTTPException(
            status_code=409,
            detail="Live execution currently supports Binance Spot Testnet only",
        )
    if (
        record.status != "connected"
        or record.revoked_at is not None
        or not record.credential_ciphertext
    ):
        raise HTTPException(status_code=409, detail="Exchange connection is not active")

    permission_summary = record.permission_summary
    prior_validation = (
        permission_summary.get("test_order_validation")
        if isinstance(permission_summary, dict)
        else None
    )
    if (
        not isinstance(permission_summary, dict)
        or permission_summary.get("environment") != "testnet"
        or permission_summary.get("key_trade_permission_verified") is not True
        or not isinstance(prior_validation, dict)
        or prior_validation.get("validated") is not True
        or prior_validation.get("matching_engine_submission") is not False
    ):
        raise HTTPException(
            status_code=409,
            detail="Verify this Binance Spot Testnet key in Accounts before execution",
        )

    configured_key = settings.exchange_encryption_key_value
    if configured_key is None:
        raise HTTPException(
            status_code=503,
            detail="Exchange credential storage is not configured",
        )
    try:
        encryption_key = parse_encryption_key(configured_key)
        credentials = decrypt_credentials(
            record.credential_ciphertext,
            key=encryption_key,
            workspace_id=record.workspace_id,
            connection_id=record.id,
            exchange=record.exchange,
            version=record.credential_key_version,
        )
    except (ValueError, ExchangeCredentialEncryptionError):
        raise HTTPException(
            status_code=503,
            detail="Exchange credentials could not be securely opened",
        ) from None

    if credentials.get("api_environment", "production") != "testnet":
        raise HTTPException(
            status_code=409,
            detail="Production exchange credentials cannot be used by the Testnet execution path",
        )
    api_key = credentials.get("api_key")
    api_secret = credentials.get("api_secret")
    key_type = credentials.get("api_key_type", "hmac")
    if not api_key or not api_secret or key_type not in {"hmac", "ed25519"}:
        raise HTTPException(
            status_code=409,
            detail="Stored Binance Spot Testnet credentials are incomplete",
        )
    expected_fingerprint = credential_fingerprint(api_key, encryption_key)
    if not hmac.compare_digest(expected_fingerprint, record.credential_fingerprint):
        raise HTTPException(
            status_code=409,
            detail="Exchange credential identity changed; reconnect and re-approve this account",
        )

    client = BinanceSpotClient(
        api_key,
        api_secret,
        key_type=key_type,
        environment="testnet",
    )
    try:
        client.sync_server_time()
        account_capability = client.verify_spot_testnet_access()
        if account_capability.get("account_spot_trading_enabled") is not True:
            raise HTTPException(
                status_code=403,
                detail="Binance Spot Testnet account trading capability is not verified",
            )
        validation = client.test_spot_order_permission(
            symbol="BTCUSDT",
            quote_order_qty="10",
        )
    except BinanceReadOnlyError:
        raise HTTPException(
            status_code=503,
            detail="Binance Spot Testnet permissions could not be reverified",
        ) from None

    if (
        validation.get("validated") is not True
        or validation.get("matching_engine_submission") is not False
    ):
        raise HTTPException(
            status_code=403,
            detail="Binance Spot Testnet order-write permission is not verified",
        )

    return BinanceSpotBrokerAdapter(
        client,
        account_connection_id=str(record.id),
        account_credential_fingerprint=record.credential_fingerprint,
    )


def build_bitget_demo_adapter(
    db: Session,
    *,
    settings: Settings,
    workspace_id: UUID,
    connection_id: UUID,
) -> BitgetUTASpotBrokerAdapter:
    """Build a broker adapter for one verified Bitget UTA Demo account.

    Production credentials are deliberately refused. Both credential roles
    are decrypted and re-verified against the same Bitget UID. Reconstruct this
    adapter immediately before each operation; do not cache it between requests.
    """
    record = db.scalar(
        select(StoredExchangeConnection).where(
            StoredExchangeConnection.id == connection_id,
            StoredExchangeConnection.workspace_id == workspace_id,
        )
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Exchange connection not found")
    if record.exchange != "bitget_uta":
        raise HTTPException(
            status_code=409,
            detail="This execution path requires a Bitget UTA Demo connection",
        )
    if (
        record.status != "connected"
        or record.revoked_at is not None
        or not record.credential_ciphertext
    ):
        raise HTTPException(status_code=409, detail="Exchange connection is not active")

    summary = record.permission_summary
    account_summary = summary.get("account_key") if isinstance(summary, dict) else None
    trade_summary = summary.get("trade_key") if isinstance(summary, dict) else None
    if (
        not isinstance(summary, dict)
        or summary.get("environment") != "demo"
        or summary.get("same_account") is not True
        or not isinstance(account_summary, dict)
        or account_summary.get("account_read") is not True
        or account_summary.get("ip_whitelist_configured") is not True
        or account_summary.get("withdraw_permission") is not False
        or account_summary.get("transfer_permission") is not False
        or not isinstance(trade_summary, dict)
        or trade_summary.get("spot_trading") is not True
        or trade_summary.get("ip_whitelist_configured") is not True
        or trade_summary.get("withdraw_permission") is not False
        or trade_summary.get("transfer_permission") is not False
        or trade_summary.get("management_write_scope") is not False
    ):
        raise HTTPException(
            status_code=409,
            detail="Verify the Bitget UTA Demo account and trade-only keys in Accounts before execution",
        )

    configured_key = settings.exchange_encryption_key_value
    if configured_key is None:
        raise HTTPException(
            status_code=503,
            detail="Exchange credential storage is not configured",
        )
    try:
        encryption_key = parse_encryption_key(configured_key)
        credentials = decrypt_credentials(
            record.credential_ciphertext,
            key=encryption_key,
            workspace_id=record.workspace_id,
            connection_id=record.id,
            exchange=record.exchange,
            version=record.credential_key_version,
        )
    except (ValueError, ExchangeCredentialEncryptionError):
        raise HTTPException(
            status_code=503,
            detail="Exchange credentials could not be securely opened",
        ) from None

    if credentials.get("api_environment", "production") != "demo":
        raise HTTPException(
            status_code=409,
            detail="Production Bitget credentials cannot be used by the Demo execution path",
        )
    credential_fields = (
        "api_key",
        "api_secret",
        "account_api_passphrase",
        "trade_api_key",
        "trade_api_secret",
        "trade_api_passphrase",
    )
    if any(
        not isinstance(credentials.get(field), str) or not credentials[field].strip()
        for field in credential_fields
    ):
        raise HTTPException(
            status_code=409,
            detail="Stored Bitget UTA Demo credentials are incomplete",
        )

    fingerprint_material = (
        f"bitget_uta|demo|{credentials['api_key']}|{credentials['trade_api_key']}"
    )
    expected_fingerprint = credential_fingerprint(fingerprint_material, encryption_key)
    if not hmac.compare_digest(expected_fingerprint, record.credential_fingerprint):
        raise HTTPException(
            status_code=409,
            detail="Exchange credential identity changed; reconnect and re-approve this account",
        )

    account_client = BitgetUTAClient(
        credentials["api_key"],
        credentials["api_secret"],
        credentials["account_api_passphrase"],
        environment="demo",
    )
    trading_client = BitgetUTAClient(
        credentials["trade_api_key"],
        credentials["trade_api_secret"],
        credentials["trade_api_passphrase"],
        environment="demo",
    )
    try:
        account_report = account_client.verify_account_read_permissions()
        trade_report = trading_client.verify_spot_trading_permissions()
        settings_payload = account_client.fetch_account_settings()
    except BitgetReadOnlyError:
        raise HTTPException(
            status_code=503,
            detail="Bitget UTA Demo permissions could not be reverified",
        ) from None

    account_uid = account_report.get("user_id")
    trade_uid = trade_report.get("user_id")
    if not isinstance(account_uid, str) or not account_uid or account_uid != trade_uid:
        raise HTTPException(
            status_code=403,
            detail="Bitget account-read and trade credentials no longer match the same UID",
        )
    if (
        account_client.environment != "demo"
        or trading_client.environment != "demo"
        or account_report.get("account_read") is not True
        or account_report.get("ip_whitelist_configured") is not True
        or account_report.get("withdraw_permission") is not False
        or account_report.get("transfer_permission") is not False
        or trade_report.get("spot_trading") is not True
        or trade_report.get("ip_whitelist_configured") is not True
        or trade_report.get("withdraw_permission") is not False
        or trade_report.get("transfer_permission") is not False
        or trade_report.get("management_write_scope") is not False
    ):
        raise HTTPException(
            status_code=403,
            detail="Bitget UTA Demo permissions do not match Atlas's required Spot-only scopes",
        )
    settings_data = settings_payload.get("data")
    if (
        not isinstance(settings_data, dict)
        or settings_data.get("accountMode") not in {"unified", "hybrid"}
    ):
        raise HTTPException(
            status_code=403,
            detail="Bitget account is not in an active UTA mode",
        )

    return BitgetUTASpotBrokerAdapter(
        trading_client,
        account_connection_id=str(record.id),
        account_credential_fingerprint=record.credential_fingerprint,
    )
