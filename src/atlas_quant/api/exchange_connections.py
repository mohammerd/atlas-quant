"""Workspace-scoped encrypted exchange account and Spot trading connections.

Only workspace owners/admins can manage or view linked exchange accounts.
Credentials are encrypted before persistence and are never returned by an API.
Every account refresh re-checks key permissions before reading private data.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from atlas_quant.api.auth import AuthenticatedPrincipal, require_authenticated_principal
from atlas_quant.api.database import get_session
from atlas_quant.api.execution_risk import (
    SpotValuationError,
    build_binance_spot_account_valuation,
    required_binance_spot_symbols,
)
from atlas_quant.api.exchange_credential_vault import (
    ExchangeCredentialEncryptionError,
    credential_fingerprint,
    decrypt_credentials,
    encrypt_credentials,
    parse_encryption_key,
)
from atlas_quant.api.models import StoredExchangeAccountSnapshot, StoredExchangeConnection
from atlas_quant.api.settings import Settings
from atlas_quant.api.workspaces import (
    ADMIN_ROLES,
    WorkspaceNotFound,
    WorkspacePermissionDenied,
    require_workspace_role,
)
from atlas_quant.execution.binance_readonly import BinanceReadOnlyError, BinanceSpotClient
from atlas_quant.execution.binance_history import fetch_binance_spot_activity_window
from atlas_quant.execution.bitget_readonly import BitgetReadOnlyError, BitgetUTAClient

router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}/exchange-connections",
    tags=["exchange-connections"],
)

ExchangeName = Literal["binance_spot", "bitget_uta"]
BinanceKeyType = Literal["hmac", "ed25519"]
ExchangeEnvironment = Literal["production", "testnet", "demo"]


class ExchangeConnectionCreate(BaseModel):
    """Private credentials submitted over TLS and never returned to the caller."""

    model_config = ConfigDict(extra="forbid")

    exchange: ExchangeName
    environment: ExchangeEnvironment = "testnet"
    binance_key_type: BinanceKeyType = "hmac"
    label: str = Field(min_length=1, max_length=80)
    api_key: SecretStr = Field(min_length=8, max_length=256)
    api_secret: SecretStr = Field(min_length=8, max_length=256)
    api_passphrase: SecretStr | None = Field(default=None, max_length=256)
    trade_api_key: SecretStr | None = Field(default=None, min_length=8, max_length=256)
    trade_api_secret: SecretStr | None = Field(default=None, min_length=8, max_length=256)
    trade_api_passphrase: SecretStr | None = Field(default=None, max_length=256)

    @model_validator(mode="before")
    @classmethod
    def default_bitget_to_production(cls, values: object) -> object:
        # Binance is Testnet-first for new connections. Bitget's current
        # connector is Production-only, so preserve that default for callers
        # that omit the environment field.
        if (
            isinstance(values, dict)
            and values.get("exchange") == "bitget_uta"
            and "environment" not in values
        ):
            return {**values, "environment": "production"}
        return values

    @model_validator(mode="after")
    def validate_provider_credentials(self) -> ExchangeConnectionCreate:
        if self.exchange == "bitget_uta":
            if self.environment not in {"production", "demo"}:
                raise ValueError("Bitget UTA supports production or demo accounts only")
            if any(value is None for value in (
                self.api_passphrase,
                self.trade_api_key,
                self.trade_api_secret,
                self.trade_api_passphrase,
            )):
                raise ValueError(
                    "Bitget requires two API keys: a read-only UTA management key and a read/write UTA trade key"
                )
            if self.api_key.get_secret_value() == self.trade_api_key.get_secret_value():
                raise ValueError("Bitget account and trading permissions require separate API keys")
        else:
            if self.environment not in {"production", "testnet"}:
                raise ValueError("Binance Spot supports production or testnet environments only")
            if any(value is not None for value in (
                self.api_passphrase,
                self.trade_api_key,
                self.trade_api_secret,
                self.trade_api_passphrase,
            )):
                raise ValueError("Bitget passphrases and the separate trade key are only valid for Bitget UTA")
        return self


class ExchangeConnectionResponse(BaseModel):
    id: UUID
    exchange: str
    environment: ExchangeEnvironment = "production"
    label: str
    api_key_hint: str
    status: str
    permission_summary: dict[str, object]
    last_synced_at: datetime | None
    created_at: datetime


def _require_admin(
    db: Session, *, user_id: UUID, workspace_id: UUID
) -> None:
    try:
        require_workspace_role(
            db, user_id=user_id, workspace_id=workspace_id, allowed_roles=ADMIN_ROLES
        )
    except WorkspaceNotFound as exc:
        raise HTTPException(status_code=404, detail="Workspace not found") from exc
    except WorkspacePermissionDenied as exc:
        raise HTTPException(status_code=403, detail="Workspace administrator access required") from exc


def _encryption_key(settings: Settings) -> bytes:
    value = settings.exchange_encryption_key_value
    if value is None:
        raise HTTPException(
            status_code=503,
            detail={"code": "exchange_vault_not_configured", "message": "Exchange credential storage is not configured."},
        )
    try:
        return parse_encryption_key(value)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Exchange credential storage is unavailable") from exc


def _safe_decimal(value: object) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(0)
    return result if result.is_finite() else Decimal(0)


def _decimal_text(value: Decimal) -> str:
    return format(value, "f")


def _binance_assets(account: dict[str, object]) -> list[dict[str, str]]:
    raw = account.get("balances")
    if not isinstance(raw, list):
        raise BinanceReadOnlyError("Binance returned an invalid Spot balance list")
    assets: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        asset = item.get("asset")
        if not isinstance(asset, str) or not asset:
            continue
        free = _safe_decimal(item.get("free"))
        locked = _safe_decimal(item.get("locked"))
        if free == 0 and locked == 0:
            continue
        assets.append({
            "asset": asset,
            "available": _decimal_text(free),
            "locked": _decimal_text(locked),
            "total": _decimal_text(free + locked),
        })
    return assets


def _bitget_assets(payload: dict[str, object]) -> list[dict[str, str]]:
    data = payload.get("data")
    raw = data.get("assets") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise BitgetReadOnlyError("Bitget returned an invalid UTA asset list")
    assets: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        coin = item.get("coin")
        if not isinstance(coin, str) or not coin:
            continue
        assets.append({
            "asset": coin,
            "equity": str(item.get("equity", "0")),
            "usd_value": str(item.get("usdValue", "0")),
            "balance": str(item.get("balance", "0")),
            "available": str(item.get("available", "0")),
            "locked": str(item.get("locked", "0")),
            "debt": str(item.get("debt", "0")),
        })
    return assets


def _normalise_binance_orders(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for row in rows[:100]:
        result.append({
            "symbol": row.get("symbol"),
            "order_id": str(row.get("orderId", "")),
            "side": row.get("side"),
            "type": row.get("type"),
            "price": str(row.get("price", "0")),
            "quantity": str(row.get("origQty", "0")),
            "filled_quantity": str(row.get("executedQty", "0")),
            "status": row.get("status"),
            "created_at": row.get("time"),
        })
    return result


def _normalise_bitget_orders(payload: dict[str, object]) -> list[dict[str, object]]:
    data = payload.get("data")
    rows = data.get("list") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    return [{
        "symbol": row.get("symbol"),
        "order_id": str(row.get("orderId", "")),
        "side": row.get("side"),
        "type": row.get("orderType"),
        "price": str(row.get("price", "0")),
        "quantity": str(row.get("qty", "0")),
        "filled_quantity": str(row.get("cumExecQty", "0")),
        "status": row.get("orderStatus"),
        "created_at": row.get("createdTime"),
    } for row in rows[:100] if isinstance(row, dict)]


def _normalise_binance_fills(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return [{
        "symbol": row.get("symbol"),
        "trade_id": str(row.get("id", "")),
        "order_id": str(row.get("orderId", "")),
        "side": "buy" if row.get("isBuyer") is True else "sell",
        "price": str(row.get("price", "0")),
        "quantity": str(row.get("qty", "0")),
        "quote_quantity": str(row.get("quoteQty", "0")),
        "fee": str(row.get("commission", "0")),
        "fee_asset": row.get("commissionAsset"),
        "created_at": row.get("time"),
    } for row in rows[:100] if isinstance(row, dict)]


def _normalise_bitget_fills(payload: dict[str, object]) -> list[dict[str, object]]:
    data = payload.get("data")
    rows = data.get("list") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    return [{
        "symbol": row.get("symbol"),
        "trade_id": str(row.get("execId", "")),
        "order_id": str(row.get("orderId", "")),
        "side": row.get("side"),
        "price": str(row.get("execPrice", "0")),
        "quantity": str(row.get("execQty", "0")),
        "quote_quantity": str(row.get("execValue", "0")),
        "fee": None,
        "fee_asset": None,
        "created_at": row.get("createdTime"),
    } for row in rows[:100] if isinstance(row, dict)]


def _credential_dict(request: ExchangeConnectionCreate) -> dict[str, str]:
    values = {
        "api_key": request.api_key.get_secret_value().strip(),
        "api_secret": request.api_secret.get_secret_value().strip(),
    }
    if request.exchange == "binance_spot":
        values["api_key_type"] = request.binance_key_type
        values["api_environment"] = request.environment
    else:
        assert request.api_passphrase is not None
        assert request.trade_api_key is not None
        assert request.trade_api_secret is not None
        assert request.trade_api_passphrase is not None
        values["api_environment"] = request.environment
        values.update({
            "account_api_passphrase": request.api_passphrase.get_secret_value().strip(),
            "trade_api_key": request.trade_api_key.get_secret_value().strip(),
            "trade_api_secret": request.trade_api_secret.get_secret_value().strip(),
            "trade_api_passphrase": request.trade_api_passphrase.get_secret_value().strip(),
        })
    return values


def _decrypt_connection(
    record: StoredExchangeConnection, *, key: bytes
) -> dict[str, str]:
    if record.status != "connected" or not record.credential_ciphertext:
        raise HTTPException(status_code=409, detail="Exchange connection is not active")
    try:
        return decrypt_credentials(
            record.credential_ciphertext,
            key=key,
            workspace_id=record.workspace_id,
            connection_id=record.id,
            exchange=record.exchange,
            version=record.credential_key_version,
        )
    except ExchangeCredentialEncryptionError as exc:
        raise HTTPException(status_code=503, detail="Exchange credential could not be opened") from exc


def _get_connection(
    db: Session, *, workspace_id: UUID, connection_id: UUID
) -> StoredExchangeConnection:
    record = db.scalar(select(StoredExchangeConnection).where(
        StoredExchangeConnection.workspace_id == workspace_id,
        StoredExchangeConnection.id == connection_id,
    ))
    if record is None:
        raise HTTPException(status_code=404, detail="Exchange connection not found")
    return record


@dataclass(frozen=True, slots=True)
class ExchangeClients:
    """Provider clients split by least-privilege credential role."""

    account: BinanceSpotClient | BitgetUTAClient
    trading: BinanceSpotClient | BitgetUTAClient


def _clients_for(exchange: str, credentials: dict[str, str]) -> ExchangeClients:
    if exchange == "binance_spot":
        environment = credentials.get("api_environment", "production")
        if environment not in {"production", "testnet"}:
            raise HTTPException(status_code=409, detail="Stored Binance environment is invalid")
        client = BinanceSpotClient(
            credentials["api_key"],
            credentials["api_secret"],
            key_type=credentials.get("api_key_type", "hmac"),
            environment=environment,
        )
        return ExchangeClients(account=client, trading=client)
    if exchange == "bitget_uta":
        environment = credentials.get("api_environment", "production")
        if environment not in {"production", "demo"}:
            raise HTTPException(status_code=409, detail="Stored Bitget environment is invalid")
        account_client = BitgetUTAClient(
            credentials["api_key"],
            credentials["api_secret"],
            credentials["account_api_passphrase"],
            environment=environment,
        )
        trading_client = BitgetUTAClient(
            credentials["trade_api_key"],
            credentials["trade_api_secret"],
            credentials["trade_api_passphrase"],
            environment=environment,
        )
        return ExchangeClients(account=account_client, trading=trading_client)
    raise HTTPException(status_code=422, detail="Unsupported exchange provider")


def _verify_exchange_permissions(
    exchange: str, clients: ExchangeClients
) -> dict[str, object]:
    """Verify exact venue scopes and bind separate Bitget keys to one UID."""
    if exchange == "binance_spot":
        client = clients.account
        assert isinstance(client, BinanceSpotClient)
        client.sync_server_time()
        if client.environment == "testnet":
            report = client.verify_spot_testnet_access()
        else:
            report = client.verify_spot_trading_permissions()
        return {
            **report,
            "environment": client.environment,
            "spot_trading_verified": report.get("spot_trading") is True,
            "account_key": report,
            "trade_key": report,
            "same_account": True,
        }

    account_client = clients.account
    trading_client = clients.trading
    assert isinstance(account_client, BitgetUTAClient)
    assert isinstance(trading_client, BitgetUTAClient)
    account_report = account_client.verify_account_read_permissions()
    trade_report = trading_client.verify_spot_trading_permissions()
    account_uid = account_report.pop("user_id", None)
    trade_uid = trade_report.pop("user_id", None)
    if not isinstance(account_uid, str) or not account_uid or account_uid != trade_uid:
        raise BitgetReadOnlyError(
            "Bitget account-read and trade keys do not belong to the same account"
        )
    return {
        "environment": account_client.environment,
        "account_key": account_report,
        "trade_key": trade_report,
        "same_account": True,
    }


def _read_account_snapshot(
    exchange: str,
    clients: ExchangeClients,
    *,
    include_raw_binance_account: bool = False,
) -> dict[str, object]:
    """Fetch live account balances and open orders using least-privilege clients."""
    if exchange == "binance_spot":
        client = clients.account
        assert isinstance(client, BinanceSpotClient)
        account = client.fetch_account()
        account_observed_at = datetime.now(UTC)
        open_orders = client.fetch_open_orders()
        symbol_universe_rows: list[dict[str, str]] = []
        symbol_universe_status = "unavailable"
        try:
            symbol_universe = client.fetch_spot_symbol_universe()
            symbol_universe_rows = [
                {"symbol": symbol, "base_asset": pair[0], "quote_asset": pair[1]}
                for symbol, pair in sorted(symbol_universe.items())
            ]
            symbol_universe_status = "available"
        except (BinanceReadOnlyError, AttributeError):
            # Preserve ordinary account display, but never let this snapshot be
            # treated as a complete activity-history registry.
            symbol_universe_rows = []
        result: dict[str, object] = {
            "exchange": exchange,
            "environment": client.environment,
            "account_scope": "Binance Spot Testnet" if client.environment == "testnet" else "Binance Spot",
            "account_mode": str(account.get("accountType", "SPOT")),
            "equity_usd": None,
            "assets": _binance_assets(account),
            "open_orders": _normalise_binance_orders(open_orders),
            "activity_read_available": True,
            "spot_symbol_universe": symbol_universe_rows,
            "spot_symbol_universe_status": symbol_universe_status,
            "last_synced_at": datetime.now(UTC),
        }
        if include_raw_binance_account:
            # These private values are consumed only by the host-side valuation step.
            # The route removes them before constructing any HTTP response or DB payload.
            result["_raw_account"] = account
            result["_account_observed_at"] = account_observed_at
        return result

    account_client = clients.account
    trading_client = clients.trading
    assert isinstance(account_client, BitgetUTAClient)
    assert isinstance(trading_client, BitgetUTAClient)
    settings = account_client.fetch_account_settings()
    account = account_client.fetch_account_assets()
    open_orders = trading_client.fetch_open_orders()
    settings_data = settings.get("data")
    account_data = account.get("data")
    return {
        "exchange": exchange,
        "environment": account_client.environment,
        "account_scope": (
            "Bitget UTA Demo" if account_client.environment == "demo"
            else "Bitget Unified Trading Account"
        ),
        "account_mode": settings_data.get("accountMode") if isinstance(settings_data, dict) else None,
        "account_level": settings_data.get("accountLevel") if isinstance(settings_data, dict) else None,
        "equity_usd": str(account_data.get("accountEquity", "0")) if isinstance(account_data, dict) else "0",
        "equity_usdt": str(account_data.get("usdtEquity", "0")) if isinstance(account_data, dict) else "0",
        "unrealised_pnl_usd": str(account_data.get("unrealisedPnl", "0")) if isinstance(account_data, dict) else "0",
        "assets": _bitget_assets(account),
        "open_orders": _normalise_bitget_orders(open_orders),
        "activity_read_available": True,
        "last_synced_at": datetime.now(UTC),
    }


def _spot_symbol_universe_from_snapshot(
    snapshot: dict[str, object],
) -> dict[str, tuple[str, str]]:
    """Validate the Spot symbol-registry rows captured with an account snapshot."""
    if snapshot.get("spot_symbol_universe_status") != "available":
        raise BinanceReadOnlyError("Spot symbol universe was not captured with this account snapshot")
    rows = snapshot.get("spot_symbol_universe")
    if not isinstance(rows, list) or not rows:
        raise BinanceReadOnlyError("Spot symbol universe snapshot is empty or malformed")
    result: dict[str, tuple[str, str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise BinanceReadOnlyError("Spot symbol universe snapshot contains a malformed row")
        symbol = row.get("symbol")
        base_asset = row.get("base_asset")
        quote_asset = row.get("quote_asset")
        if (
            not isinstance(symbol, str)
            or not isinstance(base_asset, str)
            or not isinstance(quote_asset, str)
            or not symbol.isalnum()
            or not base_asset.isalnum()
            or not quote_asset.isalnum()
            or symbol != symbol.upper()
            or base_asset != base_asset.upper()
            or quote_asset != quote_asset.upper()
            or symbol != base_asset + quote_asset
            or base_asset == quote_asset
            or symbol in result
        ):
            raise BinanceReadOnlyError("Spot symbol universe snapshot contains an invalid asset pair")
        result[symbol] = (base_asset, quote_asset)
    return dict(sorted(result.items()))


def _build_testnet_risk_valuation_evidence(
    account: dict[str, object],
    client: BinanceSpotClient,
    *,
    connection_id: UUID,
    credential_fingerprint_value: str,
    account_observed_at: datetime,
    captured_at: datetime,
) -> dict[str, object]:
    """Persist one point-in-time Testnet equity mark with its exact source evidence."""
    quote_currency = "USDT"
    anchor_instrument = "BTC/USDT"
    symbols = required_binance_spot_symbols(
        account,
        instrument_id=anchor_instrument,
        quote_currency=quote_currency,
    )
    price_snapshot = client.fetch_spot_price_snapshot(symbols)
    if (
        account_observed_at.tzinfo is None
        or account_observed_at.utcoffset() is None
    ):
        raise SpotValuationError("account observation time must be timezone-aware")
    account_time = account_observed_at.astimezone(UTC)
    mark_time = price_snapshot.retrieved_at.astimezone(UTC)
    valuation_checked_at = datetime.now(UTC)
    if abs((account_time - mark_time).total_seconds()) > 60:
        raise SpotValuationError("account balances and price marks are not contemporaneous")
    if abs((account_time - valuation_checked_at).total_seconds()) > 60:
        raise SpotValuationError("account balances and valuation capture are not contemporaneous")
    valuation = build_binance_spot_account_valuation(
        account,
        price_snapshot,
        instrument_id=anchor_instrument,
        quote_currency=quote_currency,
        account_connection_id=str(connection_id),
        account_credential_fingerprint=credential_fingerprint_value,
        now=valuation_checked_at,
        max_market_data_age_seconds=60,
    )
    return {
        "status": "available",
        "scope": "binance_spot_testnet_account_mark_to_market",
        "environment": "testnet",
        "account_connection_id": str(connection_id),
        "account_credential_fingerprint": credential_fingerprint_value,
        "quote_currency": valuation.quote_currency,
        "anchor_instrument_id": valuation.instrument_id,
        "captured_at": captured_at.astimezone(UTC).isoformat(),
        "account_observed_at": account_time.isoformat(),
        "valuation_checked_at": valuation.captured_at.isoformat(),
        "market_data_at": valuation.market_data_at.isoformat(),
        "anchor_price": format(valuation.current_price, "f"),
        "total_equity": format(valuation.total_equity, "f"),
        "available_quote_balance": format(valuation.available_quote_balance, "f"),
        "gross_exposure": format(valuation.current_gross_exposure, "f"),
        "prices": {
            symbol: format(price, "f")
            for symbol, price in price_snapshot.prices
        },
        "assets": [
            {
                "asset": item.asset,
                "available_quantity": format(item.available_quantity, "f"),
                "locked_quantity": format(item.locked_quantity, "f"),
                "unit_price": format(item.unit_price, "f"),
                "available_value": format(item.available_value, "f"),
                "total_value": format(item.total_value, "f"),
            }
            for item in valuation.assets
        ],
        # This record is a valuation point, not a completed daily PnL statement.
        "daily_history": {
            "status": "not_established",
            "reason_code": "utc_baseline_and_complete_activity_history_required",
        },
    }


def _public_exchange_snapshot_payload(
    payload: dict[str, object],
) -> dict[str, object]:
    """Remove server-side credential identity metadata from every API snapshot view."""
    result = dict(payload)
    risk_valuation = result.get("risk_valuation")
    if isinstance(risk_valuation, dict):
        public_valuation = dict(risk_valuation)
        public_valuation.pop("account_credential_fingerprint", None)
        result["risk_valuation"] = public_valuation
    return result


def _translate_provider_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (BinanceReadOnlyError, BitgetReadOnlyError)):
        text = str(exc)
        if "same account" in text.lower():
            return HTTPException(
                status_code=403,
                detail={"code": "exchange_account_mismatch", "message": text},
            )
        if (
            "permission" in text.lower()
            or "read-only" in text.lower()
            or "whitelist" in text.lower()
            or "trusted ip" in text.lower()
            or "error code -2015" in text.lower()
            or "error code -2014" in text.lower()
            or "error code -1022" in text.lower()
        ):
            return HTTPException(status_code=403, detail={"code": "exchange_permissions_rejected", "message": text})
        return HTTPException(status_code=502, detail={"code": "exchange_request_failed", "message": text})
    return HTTPException(status_code=502, detail={"code": "exchange_request_failed", "message": "Exchange request could not be completed."})


def _connection_response(record: StoredExchangeConnection) -> ExchangeConnectionResponse:
    return ExchangeConnectionResponse(
        id=record.id,
        exchange=record.exchange,
        environment=(
            record.permission_summary.get("environment", "production")
            if record.permission_summary.get("environment") in {"production", "testnet", "demo"}
            else "production"
        ),
        label=record.label,
        api_key_hint=record.api_key_hint,
        status=record.status,
        permission_summary=record.permission_summary,
        last_synced_at=record.last_synced_at,
        created_at=record.created_at,
    )


@router.get("", response_model=list[ExchangeConnectionResponse])
def list_exchange_connections(
    workspace_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> list[ExchangeConnectionResponse]:
    """List active exchange connections for a workspace owner/admin."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    rows = db.scalars(
        select(StoredExchangeConnection)
        .where(StoredExchangeConnection.workspace_id == workspace_id)
        .order_by(StoredExchangeConnection.created_at.desc())
    ).all()
    return [_connection_response(row) for row in rows]


@router.post("", response_model=ExchangeConnectionResponse, status_code=status.HTTP_201_CREATED)
def create_exchange_connection(
    workspace_id: UUID,
    body: ExchangeConnectionCreate,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> ExchangeConnectionResponse:
    """Verify least-privilege account and trade scopes before saving encrypted credentials."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    settings: Settings = request.app.state.settings
    key = _encryption_key(settings)
    credentials = _credential_dict(body)
    clients = _clients_for(body.exchange, credentials)
    try:
        permission_report = _verify_exchange_permissions(body.exchange, clients)
        _read_account_snapshot(body.exchange, clients)
    except (BinanceReadOnlyError, BitgetReadOnlyError) as exc:
        raise _translate_provider_error(exc) from exc

    normalized_label = body.label.strip()
    if not normalized_label:
        raise HTTPException(status_code=422, detail="Connection label must not be blank")
    fingerprint_material = credentials["api_key"] + "|" + credentials.get("trade_api_key", "")
    legacy_fingerprint: str | None = None
    environment = credentials.get("api_environment", body.environment)
    fingerprint_material = f"{body.exchange}|{environment}|{fingerprint_material}"
    if body.exchange == "binance_spot" and environment == "production":
        # Recognize pre-environment Binance records so existing production
        # connections remain unique when reconnecting an existing account.
        legacy_fingerprint = credential_fingerprint(
            credentials["api_key"] + "|" + credentials.get("trade_api_key", ""),
            key,
        )
    elif body.exchange == "bitget_uta" and environment == "production":
        # Preserve the pre-environment Bitget credential identity for existing links.
        legacy_fingerprint = credential_fingerprint(
            credentials["api_key"] + "|" + credentials.get("trade_api_key", ""),
            key,
        )
    fingerprint = credential_fingerprint(fingerprint_material, key)
    lookup_fingerprints = [fingerprint]
    if legacy_fingerprint is not None:
        lookup_fingerprints.append(legacy_fingerprint)
    existing = db.scalar(select(StoredExchangeConnection).where(
        StoredExchangeConnection.workspace_id == workspace_id,
        StoredExchangeConnection.exchange == body.exchange,
        StoredExchangeConnection.credential_fingerprint.in_(lookup_fingerprints),
    ))
    if existing is not None:
        if existing.status != "permission_changed":
            raise HTTPException(status_code=409, detail="This exchange API key is already connected to this workspace")
        try:
            existing.credential_ciphertext = encrypt_credentials(
                credentials,
                key=key,
                workspace_id=workspace_id,
                connection_id=existing.id,
                exchange=body.exchange,
                version=existing.credential_key_version,
            )
        except ExchangeCredentialEncryptionError as exc:
            raise HTTPException(status_code=503, detail="Could not securely store exchange credentials") from exc
        existing.label = normalized_label
        existing.api_key_hint = credentials.get("trade_api_key", credentials["api_key"])[-4:] if body.exchange == "bitget_uta" else credentials["api_key"][-4:]
        existing.credential_fingerprint = fingerprint
        existing.permission_summary = permission_report
        existing.status = "connected"
        existing.last_synced_at = datetime.now(UTC)
        existing.last_error_code = None
        db.flush()
        db.commit()
        return _connection_response(existing)

    connection_id = uuid4()
    try:
        ciphertext = encrypt_credentials(
            credentials,
            key=key,
            workspace_id=workspace_id,
            connection_id=connection_id,
            exchange=body.exchange,
            version=1,
        )
    except ExchangeCredentialEncryptionError as exc:
        raise HTTPException(status_code=503, detail="Could not securely store exchange credentials") from exc

    record = StoredExchangeConnection(
        id=connection_id,
        workspace_id=workspace_id,
        created_by_user_id=principal.user_id,
        exchange=body.exchange,
        label=normalized_label,
        api_key_hint=(credentials.get("trade_api_key", credentials["api_key"])[-4:] if body.exchange == "bitget_uta" else credentials["api_key"][-4:]),
        credential_fingerprint=fingerprint,
        credential_ciphertext=ciphertext,
        credential_key_version=1,
        permission_summary=permission_report,
        status="connected",
        last_synced_at=datetime.now(UTC),
    )
    db.add(record)
    try:
        db.flush()
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="This exchange API key is already connected to this workspace") from None

    return _connection_response(record)


@router.post("/{connection_id}/account")
def refresh_exchange_account(
    workspace_id: UUID,
    connection_id: UUID,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Re-verify both key roles and read live account balances and open orders."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    record = _get_connection(db, workspace_id=workspace_id, connection_id=connection_id)
    settings: Settings = request.app.state.settings
    key = _encryption_key(settings)
    credentials = _decrypt_connection(record, key=key)
    clients = _clients_for(record.exchange, credentials)
    try:
        permission_report = _verify_exchange_permissions(record.exchange, clients)
        is_testnet_binance = (
            record.exchange == "binance_spot"
            and credentials.get("api_environment", "production") == "testnet"
        )
        snapshot = _read_account_snapshot(
            record.exchange,
            clients,
            include_raw_binance_account=is_testnet_binance,
        )
    except (BinanceReadOnlyError, BitgetReadOnlyError) as exc:
        if (
            "permission" in str(exc).lower()
            or "read-only" in str(exc).lower()
            or "whitelist" in str(exc).lower()
            or "trusted ip" in str(exc).lower()
        ):
            record.status = "permission_changed"
            record.last_error_code = "provider_permissions_changed"
            record.credential_ciphertext = None
            db.flush()
            db.commit()
        raise _translate_provider_error(exc) from exc
    captured_at = datetime.now(UTC)
    raw_account = snapshot.pop("_raw_account", None)
    account_observed_at = snapshot.pop("_account_observed_at", None)
    if record.exchange != "binance_spot":
        risk_valuation: dict[str, object] = {
            "status": "unavailable",
            "reason_code": "provider_not_qualified_for_spot_risk_valuation",
        }
    elif not is_testnet_binance:
        risk_valuation = {
            "status": "unavailable",
            "reason_code": "testnet_valuation_only",
        }
    elif (
        not isinstance(raw_account, dict)
        or not isinstance(account_observed_at, datetime)
    ):
        risk_valuation = {
            "status": "unavailable",
            "reason_code": "signed_account_evidence_unavailable",
        }
    else:
        client = clients.account
        assert isinstance(client, BinanceSpotClient)
        try:
            risk_valuation = _build_testnet_risk_valuation_evidence(
                raw_account,
                client,
                connection_id=record.id,
                credential_fingerprint_value=record.credential_fingerprint,
                account_observed_at=account_observed_at,
                captured_at=captured_at,
            )
        except BinanceReadOnlyError:
            risk_valuation = {
                "status": "unavailable",
                "reason_code": "spot_mark_data_unavailable",
            }
        except ValueError:
            risk_valuation = {
                "status": "unavailable",
                "reason_code": "account_valuation_rejected",
            }
    snapshot["risk_valuation"] = risk_valuation
    snapshot_payload = {
        "environment": snapshot.get("environment", "production"),
        "account_scope": snapshot["account_scope"],
        "assets": snapshot["assets"],
        "open_orders": snapshot["open_orders"],
        "activity_read_available": snapshot.get("activity_read_available", False),
        "spot_symbol_universe": snapshot.get("spot_symbol_universe", []),
        "spot_symbol_universe_status": snapshot.get("spot_symbol_universe_status", "unavailable"),
        "risk_valuation": risk_valuation,
    }
    canonical_snapshot = json.dumps(
        {
            "workspace_id": str(workspace_id),
            "connection_id": str(connection_id),
            "exchange": record.exchange,
            "captured_at": captured_at.isoformat(),
            "payload": snapshot_payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    persisted_snapshot = StoredExchangeAccountSnapshot(
        workspace_id=workspace_id,
        connection_id=connection_id,
        exchange=record.exchange,
        captured_at=captured_at,
        payload=snapshot_payload,
        content_hash=hashlib.sha256(canonical_snapshot.encode("utf-8")).hexdigest(),
    )
    db.add(persisted_snapshot)
    record.permission_summary = permission_report
    record.last_synced_at = captured_at
    record.last_error_code = None
    db.flush()
    db.commit()
    response_snapshot = _public_exchange_snapshot_payload(snapshot)
    return {
        "connection": _connection_response(record).model_dump(mode="json"),
        "account": response_snapshot,
        "snapshot_id": str(persisted_snapshot.id),
        "snapshot_captured_at": captured_at.isoformat(),
        "snapshot_hash": persisted_snapshot.content_hash,
    }


@router.get("/{connection_id}/snapshots")
def list_exchange_account_snapshots(
    workspace_id: UUID,
    connection_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, object]:
    """Return recent persisted balance/order snapshots for a connected account."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    _get_connection(db, workspace_id=workspace_id, connection_id=connection_id)
    rows = db.scalars(
        select(StoredExchangeAccountSnapshot)
        .where(
            StoredExchangeAccountSnapshot.workspace_id == workspace_id,
            StoredExchangeAccountSnapshot.connection_id == connection_id,
        )
        .order_by(StoredExchangeAccountSnapshot.captured_at.desc())
        .limit(limit)
    ).all()
    snapshots = []
    for row in rows:
        captured_at = row.captured_at
        if captured_at.tzinfo is None or captured_at.utcoffset() is None:
            captured_at = captured_at.replace(tzinfo=UTC)
        snapshots.append({
            "id": str(row.id),
            "exchange": row.exchange,
            "captured_at": captured_at.isoformat(),
            "content_hash": row.content_hash,
            "account": _public_exchange_snapshot_payload(row.payload),
        })
    return {"snapshots": snapshots}


@router.get("/{connection_id}/activity")
def read_exchange_activity(
    workspace_id: UUID,
    connection_id: UUID,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
    symbol: str = Query(default="BTCUSDT", min_length=5, max_length=20, pattern=r"^[A-Za-z0-9]{5,20}$"),
    limit: int = Query(default=50, ge=1, le=100),
) -> dict[str, object]:
    """Read-only open orders and recent fills for one Spot symbol."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    record = _get_connection(db, workspace_id=workspace_id, connection_id=connection_id)
    if not record.credential_ciphertext:
        raise HTTPException(status_code=409, detail="Exchange connection is not active")
    settings: Settings = request.app.state.settings
    key = _encryption_key(settings)
    credentials = _decrypt_connection(record, key=key)
    clients = _clients_for(record.exchange, credentials)
    try:
        _verify_exchange_permissions(record.exchange, clients)
        coverage: dict[str, object]
        if record.exchange == "binance_spot":
            client = clients.trading
            assert isinstance(client, BinanceSpotClient)
            observed_at = datetime.now(UTC)
            utc_day_start = observed_at.replace(hour=0, minute=0, second=0, microsecond=0)
            activity_window = fetch_binance_spot_activity_window(
                client,
                symbol=symbol.upper(),
                start_time_ms=int(utc_day_start.timestamp() * 1000),
                end_time_ms=int(observed_at.timestamp() * 1000),
                limit=1000,
                max_requests_per_feed=16,
            )
            # Show the most recent records first; the helper preserves deterministic
            # chronological ordering for its completeness and de-duplication checks.
            orders = _normalise_binance_orders(list(reversed(activity_window.orders)))
            fills = _normalise_binance_fills(list(reversed(activity_window.fills)))
            coverage = {
                "status": "complete" if activity_window.complete else "incomplete",
                "complete": activity_window.complete,
                "window_start": utc_day_start.isoformat(),
                "window_end": observed_at.isoformat(),
                "orders_complete": activity_window.orders_complete,
                "fills_complete": activity_window.fills_complete,
                "order_requests": activity_window.order_requests,
                "fill_requests": activity_window.fill_requests,
                "unresolved_order_windows": [
                    list(window) for window in activity_window.unresolved_order_windows
                ],
                "unresolved_fill_windows": [
                    list(window) for window in activity_window.unresolved_fill_windows
                ],
            }
        else:
            client = clients.trading
            assert isinstance(client, BitgetUTAClient)
            now_ms = int(datetime.now(UTC).timestamp() * 1000)
            start_ms = now_ms - 7 * 24 * 60 * 60 * 1000
            orders = _normalise_bitget_orders(client.fetch_open_orders(symbol=symbol.upper(), limit=limit))
            history = client.fetch_order_history(
                symbol=symbol.upper(), start_time_ms=start_ms, end_time_ms=now_ms, limit=limit
            )
            fills_payload = client.fetch_fills(
                symbol=symbol.upper(), start_time_ms=start_ms, end_time_ms=now_ms, limit=limit
            )
            orders = orders + _normalise_bitget_orders(history)
            fills = _normalise_bitget_fills(fills_payload)
            coverage = {
                "status": "not_established",
                "complete": False,
                "reason": "Bitget pagination completeness is not yet verified by Atlas.",
            }
    except HTTPException:
        raise
    except (BinanceReadOnlyError, BitgetReadOnlyError) as exc:
        raise _translate_provider_error(exc) from exc
    record.last_synced_at = datetime.now(UTC)
    record.last_error_code = None
    db.flush()
    db.commit()
    return {
        "exchange": record.exchange,
        "environment": clients.account.environment,
        "symbol": symbol.upper(),
        "orders": orders[:100],
        "fills": fills[:100],
        "coverage": coverage,
        "fetched_at": datetime.now(UTC),
    }


@router.post("/{connection_id}/verify-trading")
def verify_binance_testnet_trading_permission(
    workspace_id: UUID,
    connection_id: UUID,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> dict[str, object]:
    """Validate Testnet order-write permission without creating a matching-engine order."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    record = _get_connection(db, workspace_id=workspace_id, connection_id=connection_id)
    if record.exchange != "binance_spot":
        raise HTTPException(status_code=409, detail="This verification is only available for Binance Spot Testnet")
    settings: Settings = request.app.state.settings
    key = _encryption_key(settings)
    credentials = _decrypt_connection(record, key=key)
    if credentials.get("api_environment", "production") != "testnet":
        raise HTTPException(status_code=409, detail="This verification is only available for Binance Spot Testnet")

    clients = _clients_for(record.exchange, credentials)
    client = clients.trading
    assert isinstance(client, BinanceSpotClient)
    try:
        client.sync_server_time()
        client.verify_spot_testnet_access()
        validation = client.test_spot_order_permission(
            symbol="BTCUSDT",
            quote_order_qty="10",
        )
    except BinanceReadOnlyError as exc:
        raise _translate_provider_error(exc) from exc

    verified_at = datetime.now(UTC)
    permission_summary = dict(record.permission_summary)
    permission_summary.update({
        "environment": "testnet",
        "spot_trading": True,
        "spot_trading_verified": True,
        "key_trade_permission_verified": True,
        "trade_permission_verification_method": "signed_test_order_endpoint",
        "test_order_validation": validation,
        "test_order_validated_at": verified_at.isoformat(),
    })
    record.permission_summary = permission_summary
    record.last_synced_at = verified_at
    record.last_error_code = None
    db.flush()
    db.commit()
    return {
        "connection": _connection_response(record).model_dump(mode="json"),
        "validation": {
            **validation,
            "validated_at": verified_at.isoformat(),
            "note": "Binance validated the Testnet order request; it was not sent to the matching engine.",
        },
    }


@router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_exchange_connection(
    workspace_id: UUID,
    connection_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> Response:
    """Disconnect an exchange and delete its encrypted credentials."""
    _require_admin(db, user_id=principal.user_id, workspace_id=workspace_id)
    record = _get_connection(db, workspace_id=workspace_id, connection_id=connection_id)
    db.delete(record)
    db.flush()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
