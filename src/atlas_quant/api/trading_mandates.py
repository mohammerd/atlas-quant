"""Human-confirmed, workspace-scoped trading mandate management API.

These routes persist authority records only. They do not submit orders or enable
a broker connection. Every private request requires a trusted authenticated
principal installed by an upstream identity-verification adapter.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from atlas_quant.api.auth import AuthenticatedPrincipal, require_authenticated_principal
from atlas_quant.api.database import get_session
from atlas_quant.api.models import StoredExchangeConnection
from atlas_quant.api.trading_mandate_store import (
    TradingMandateAlreadyRevoked,
    TradingMandateIntegrityError,
    TradingMandateNotFound,
    _domain_mandate,
    create_trading_mandate,
    get_trading_mandate,
    list_trading_mandates,
    revoke_trading_mandate,
    verify_trading_mandate_audit,
)
from atlas_quant.api.workspaces import WorkspaceNotFound, WorkspacePermissionDenied
from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import OrderType
from atlas_quant.execution.mandates import TradingMandate

router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}/trading-mandates",
    tags=["trading-mandates"],
)


class TradingMandateApprovalRequest(BaseModel):
    """Exact mandate terms submitted by a verified human as an approval action."""

    approval_confirmation: Literal[True]
    account_connection_id: UUID
    strategy_id: str = Field(min_length=1, max_length=128)
    strategy_version: str = Field(min_length=1, max_length=128)
    instrument_ids: list[str] = Field(min_length=1, max_length=25)
    allowed_sides: list[Side] = Field(min_length=1, max_length=2)
    allowed_order_types: list[OrderType] = Field(min_length=1, max_length=2)
    allowed_time_in_force: list[Literal["GTC", "IOC", "FOK"]] = Field(
        min_length=1, max_length=3
    )
    quote_currency: str = Field(min_length=2, max_length=12)
    max_order_notional: Decimal = Field(gt=0)
    max_position_notional: Decimal = Field(gt=0)
    max_gross_exposure: Decimal = Field(gt=0)
    max_daily_loss: Decimal = Field(gt=0)
    max_slippage_bps: Decimal = Field(ge=0)
    max_orders_per_day: int = Field(ge=1, le=10_000)
    max_market_data_age_seconds: int = Field(ge=1, le=86_400)
    max_pretrade_age_seconds: int = Field(ge=1, le=3_600)
    valid_from: datetime
    expires_at: datetime

    @field_validator("strategy_id", "strategy_version", "quote_currency")
    @classmethod
    def normalize_identifiers(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("field must not be blank")
        return normalized

    @field_validator("instrument_ids")
    @classmethod
    def normalize_instruments(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value for value in normalized):
            raise ValueError("instrument identifiers must not be blank")
        if len(set(normalized)) != len(normalized):
            raise ValueError("instrument identifiers must not contain duplicates")
        return normalized

    @field_validator("valid_from", "expires_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("mandate timestamps must include a timezone")
        return value.astimezone(UTC)


class TradingMandateResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    mandate_id: str
    fingerprint: str
    account_connection_id: UUID | None
    execution_provider: Literal["binance_spot", "bitget_uta"] | None
    strategy_id: str
    strategy_version: str
    instrument_ids: list[str]
    allowed_sides: list[Side]
    allowed_order_types: list[OrderType]
    allowed_time_in_force: list[str]
    quote_currency: str
    max_order_notional: Decimal
    max_position_notional: Decimal
    max_gross_exposure: Decimal
    max_daily_loss: Decimal
    max_slippage_bps: Decimal
    max_orders_per_day: int
    max_market_data_age_seconds: int
    max_pretrade_age_seconds: int
    valid_from: datetime
    expires_at: datetime
    approved_by_user_id: UUID
    approved_at: datetime
    revoked_by_user_id: UUID | None
    revoked_at: datetime | None
    revocation_reason: str | None
    status: Literal["scheduled", "active", "expired", "revoked"]
    audit_chain_verified: bool
    order_submission_enabled: Literal[False] = False


class TradingMandateListResponse(BaseModel):
    mandates: list[TradingMandateResponse]


class TradingMandateRevocationRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("revocation reason must not be blank")
        return normalized


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _to_response(db: Session, record) -> TradingMandateResponse:
    if not verify_trading_mandate_audit(db, record=record):
        raise HTTPException(status_code=409, detail="Trading mandate audit integrity check failed")
    mandate = _domain_mandate(record)
    now = datetime.now(UTC)
    if record.revoked_at is not None:
        state = "revoked"
    elif mandate.expires_at <= now:
        state = "expired"
    elif mandate.valid_from > now:
        state = "scheduled"
    else:
        state = "active"
    return TradingMandateResponse(
        id=record.id,
        workspace_id=record.workspace_id,
        mandate_id=record.mandate_id,
        fingerprint=record.fingerprint,
        account_connection_id=(
            UUID(mandate.account_connection_id)
            if mandate.account_connection_id is not None else None
        ),
        execution_provider=mandate.execution_provider,
        strategy_id=mandate.strategy_id,
        strategy_version=mandate.strategy_version,
        instrument_ids=list(mandate.instrument_ids),
        allowed_sides=list(mandate.allowed_sides),
        allowed_order_types=list(mandate.allowed_order_types),
        allowed_time_in_force=list(mandate.allowed_time_in_force),
        quote_currency=mandate.quote_currency,
        max_order_notional=mandate.max_order_notional,
        max_position_notional=mandate.max_position_notional,
        max_gross_exposure=mandate.max_gross_exposure,
        max_daily_loss=mandate.max_daily_loss,
        max_slippage_bps=mandate.max_slippage_bps,
        max_orders_per_day=mandate.max_orders_per_day,
        max_market_data_age_seconds=mandate.max_market_data_age_seconds,
        max_pretrade_age_seconds=mandate.max_pretrade_age_seconds,
        valid_from=mandate.valid_from,
        expires_at=mandate.expires_at,
        approved_by_user_id=record.approved_by_user_id,
        approved_at=_as_utc(record.approved_at),
        revoked_by_user_id=record.revoked_by_user_id,
        revoked_at=_as_utc(record.revoked_at) if record.revoked_at is not None else None,
        revocation_reason=record.revocation_reason,
        status=state,
        audit_chain_verified=True,
    )


@router.post("", response_model=TradingMandateResponse, status_code=status.HTTP_201_CREATED)
def approve_trading_mandate(
    workspace_id: UUID,
    payload: TradingMandateApprovalRequest,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> TradingMandateResponse:
    """Persist the exact terms a workspace owner/admin explicitly approved."""
    now = datetime.now(UTC)
    try:
        connection = db.scalar(select(StoredExchangeConnection).where(
            StoredExchangeConnection.id == payload.account_connection_id,
            StoredExchangeConnection.workspace_id == workspace_id,
        ))
        if connection is None or connection.created_by_user_id != principal.user_id:
            raise HTTPException(status_code=404, detail="Connected account not found")
        if (
            connection.status != "connected"
            or connection.revoked_at is not None
            or not connection.credential_ciphertext
        ):
            raise HTTPException(status_code=409, detail="Connected account is not active")
        permission = connection.permission_summary or {}
        if connection.exchange == "binance_spot":
            trade_ready = (
                permission.get("reading") is True
                and permission.get("spot_trading") is True
                and permission.get("ip_restricted") is True
                and permission.get("withdrawals") is False
                and permission.get("transfers") is False
            )
        elif connection.exchange == "bitget_uta":
            account_key = permission.get("account_key", {})
            trade_key = permission.get("trade_key", {})
            trade_ready = (
                permission.get("same_account") is True
                and isinstance(account_key, dict)
                and account_key.get("account_read") is True
                and account_key.get("ip_whitelist_configured") is True
                and isinstance(trade_key, dict)
                and trade_key.get("spot_trading") is True
                and trade_key.get("ip_whitelist_configured") is True
                and trade_key.get("withdraw_permission") is False
                and trade_key.get("transfer_permission") is False
                and trade_key.get("management_write_scope") is False
            )
        else:
            trade_ready = False
        if not trade_ready:
            raise HTTPException(
                status_code=409,
                detail="Connected account does not have a verified least-privilege Spot trading permission profile",
            )
        mandate = TradingMandate(
            mandate_id=uuid4().hex,
            workspace_id=str(workspace_id),
            strategy_id=payload.strategy_id,
            strategy_version=payload.strategy_version,
            instrument_ids=tuple(payload.instrument_ids),
            allowed_sides=tuple(payload.allowed_sides),
            allowed_order_types=tuple(payload.allowed_order_types),
            allowed_time_in_force=tuple(payload.allowed_time_in_force),
            quote_currency=payload.quote_currency.upper(),
            max_order_notional=payload.max_order_notional,
            max_position_notional=payload.max_position_notional,
            max_gross_exposure=payload.max_gross_exposure,
            max_daily_loss=payload.max_daily_loss,
            max_slippage_bps=payload.max_slippage_bps,
            max_orders_per_day=payload.max_orders_per_day,
            max_market_data_age_seconds=payload.max_market_data_age_seconds,
            max_pretrade_age_seconds=payload.max_pretrade_age_seconds,
            valid_from=payload.valid_from,
            expires_at=payload.expires_at,
            approved_by=str(principal.user_id),
            approved_at=now,
            approved_actor_type="human",
            account_connection_id=str(connection.id),
            execution_provider=connection.exchange,
        )
        record = create_trading_mandate(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            mandate=mandate,
        )
        db.commit()
        db.refresh(record)
        return _to_response(db, record)
    except (WorkspaceNotFound, WorkspacePermissionDenied) as exc:
        db.rollback()
        code = 404 if isinstance(exc, WorkspaceNotFound) else 403
        raise HTTPException(status_code=code, detail="Workspace permission denied") from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Trading mandate could not be persisted") from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("", response_model=TradingMandateListResponse)
def read_trading_mandates(
    workspace_id: UUID,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TradingMandateListResponse:
    try:
        records = list_trading_mandates(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            limit=limit,
        )
        return TradingMandateListResponse(
            mandates=[_to_response(db, record) for record in records]
        )
    except WorkspaceNotFound as exc:
        raise HTTPException(status_code=404, detail="Workspace not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{mandate_id}", response_model=TradingMandateResponse)
def read_trading_mandate(
    workspace_id: UUID,
    mandate_id: str,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> TradingMandateResponse:
    try:
        record = get_trading_mandate(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            mandate_id=mandate_id,
        )
        return _to_response(db, record)
    except (WorkspaceNotFound, TradingMandateNotFound) as exc:
        raise HTTPException(status_code=404, detail="Trading mandate not found") from exc


@router.post("/{mandate_id}/revoke", response_model=TradingMandateResponse)
def revoke_mandate(
    workspace_id: UUID,
    mandate_id: str,
    payload: TradingMandateRevocationRequest,
    db: Annotated[Session, Depends(get_session)],
    principal: Annotated[AuthenticatedPrincipal, Depends(require_authenticated_principal)],
) -> TradingMandateResponse:
    try:
        record = revoke_trading_mandate(
            db,
            user_id=principal.user_id,
            workspace_id=workspace_id,
            mandate_id=mandate_id,
            reason=payload.reason,
            now=datetime.now(UTC),
        )
        db.commit()
        db.refresh(record)
        return _to_response(db, record)
    except (WorkspaceNotFound, TradingMandateNotFound) as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail="Trading mandate not found") from exc
    except WorkspacePermissionDenied as exc:
        db.rollback()
        raise HTTPException(status_code=403, detail="Workspace permission denied") from exc
    except TradingMandateAlreadyRevoked as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (TradingMandateIntegrityError, ValueError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
