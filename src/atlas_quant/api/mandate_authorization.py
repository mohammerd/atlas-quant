"""Trusted host bridge from persisted mandate approvals to deterministic order gates.

This service loads and verifies an approved mandate from the workspace store,
then applies the pure authorization policy to a caller-supplied, host-derived
order, pre-trade decision and current account snapshot. It does not create an
execution proposal, submit an order, or contact an exchange.
"""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas_quant.api.models import StoredExchangeConnection
from atlas_quant.api.trading_mandate_store import (
    TradingMandateIntegrityError,
    _domain_mandate,
    get_trading_mandate,
    verify_trading_mandate_audit,
)
from atlas_quant.api.workspaces import ADMIN_ROLES, require_workspace_role
from atlas_quant.execution.contracts import ExecutionRequest
from atlas_quant.execution.mandates import (
    MandateAccountSnapshot,
    MandateAuthorization,
    authorize_mandated_order,
)
from atlas_quant.paper.pretrade import PreTradeDecision


def authorize_persisted_mandate(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    mandate_id: str,
    account_connection_id: UUID,
    request: ExecutionRequest,
    pretrade: PreTradeDecision,
    snapshot: MandateAccountSnapshot,
    now: datetime,
) -> MandateAuthorization:
    """Apply an approved stored mandate to one exact order under fresh evidence.

    Only a current workspace owner/admin may invoke this host-side function.
    The pre-trade decision and account snapshot must be produced by trusted
    Atlas services, never accepted verbatim from a browser or model. The
    mandate's persisted fingerprint and complete approval/revocation event
    chain are verified before any authorization result is returned.
    """
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=ADMIN_ROLES,
    )
    record = get_trading_mandate(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        mandate_id=mandate_id,
    )
    if not verify_trading_mandate_audit(db, record=record):
        raise TradingMandateIntegrityError(
            "stored mandate terms or approval/revocation event history failed verification"
        )
    mandate = _domain_mandate(record)
    if (
        mandate.account_connection_id is None
        or mandate.account_connection_id != str(account_connection_id)
    ):
        raise TradingMandateIntegrityError(
            "standing mandate is not bound to this exact exchange account"
        )
    connection = db.scalar(
        select(StoredExchangeConnection).where(
            StoredExchangeConnection.id == account_connection_id,
            StoredExchangeConnection.workspace_id == workspace_id,
        )
    )
    if (
        connection is None
        or connection.status != "connected"
        or connection.revoked_at is not None
        or not connection.credential_ciphertext
    ):
        raise TradingMandateIntegrityError(
            "the exchange account connection is no longer active"
        )
    if connection.credential_fingerprint != mandate.account_credential_fingerprint:
        raise TradingMandateIntegrityError(
            "the exchange account credentials changed after mandate approval"
        )
    return authorize_mandated_order(
        mandate,
        request,
        pretrade,
        snapshot,
        workspace_id=str(workspace_id),
        now=now,
        account_connection_id=str(account_connection_id),
    )
