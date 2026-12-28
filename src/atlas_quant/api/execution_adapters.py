"""Trusted host construction for account-bound Binance Spot Testnet adapters.

The factory deliberately refuses Production and Bitget. It decrypts credentials
inside the API host, checks the immutable account fingerprint, and repeats the
non-executing Testnet permission probe immediately before returning an adapter.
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
