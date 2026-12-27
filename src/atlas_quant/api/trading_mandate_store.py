"""Workspace-scoped persistence and tamper-evident audit for trading mandates.

This module stores human-approved mandate terms and revocations. It does not
create orders, connect to a broker, or enable live execution.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, DecimalException
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas_quant.api.models import StoredTradingMandate, TradingMandateEvent
from atlas_quant.api.workspaces import (
    ADMIN_ROLES,
    READ_ROLES,
    require_workspace_role,
)
from atlas_quant.compliance.policy import Side
from atlas_quant.execution.contracts import OrderType
from atlas_quant.execution.mandates import TradingMandate


class TradingMandateNotFound(Exception):
    """The mandate does not exist in the selected workspace."""


class TradingMandateAlreadyRevoked(Exception):
    """A revoked mandate cannot be reactivated."""


class TradingMandateIntegrityError(Exception):
    """Stored terms or audit events do not match their recorded fingerprints."""


def _utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _db_utc(value: datetime) -> datetime:
    """SQLite may return timezone-naive values for DateTime(timezone=True)."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value: datetime) -> str:
    return _db_utc(value).isoformat().replace("+00:00", "Z")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _mandate_payload(mandate: TradingMandate) -> dict[str, object]:
    payload: dict[str, object] = {
        "mandate_id": mandate.mandate_id,
        "workspace_id": mandate.workspace_id,
        "strategy_id": mandate.strategy_id,
        "strategy_version": mandate.strategy_version,
        "instrument_ids": list(mandate.instrument_ids),
        "allowed_sides": [item.value for item in mandate.allowed_sides],
        "allowed_order_types": [item.value for item in mandate.allowed_order_types],
        "allowed_time_in_force": list(mandate.allowed_time_in_force),
        "quote_currency": mandate.quote_currency,
        "max_order_notional": str(mandate.max_order_notional),
        "max_position_notional": str(mandate.max_position_notional),
        "max_gross_exposure": str(mandate.max_gross_exposure),
        "max_daily_loss": str(mandate.max_daily_loss),
        "max_slippage_bps": str(mandate.max_slippage_bps),
        "max_orders_per_day": mandate.max_orders_per_day,
        "max_market_data_age_seconds": mandate.max_market_data_age_seconds,
        "max_pretrade_age_seconds": mandate.max_pretrade_age_seconds,
        "valid_from": _iso(mandate.valid_from),
        "expires_at": _iso(mandate.expires_at),
        "approved_by": mandate.approved_by,
        "approved_at": _iso(mandate.approved_at),
        "approved_actor_type": mandate.approved_actor_type,
    }
    if mandate.account_connection_id is not None:
        payload["account_connection_id"] = mandate.account_connection_id
        payload["account_credential_fingerprint"] = mandate.account_credential_fingerprint
    return payload


def _parse_datetime(payload: dict[str, object], key: str) -> datetime:
    value = payload.get(key)
    if not isinstance(value, str):
        raise TradingMandateIntegrityError(f"stored mandate {key} is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise TradingMandateIntegrityError(f"stored mandate {key} is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise TradingMandateIntegrityError(f"stored mandate {key} is not timezone-aware")
    return parsed.astimezone(UTC)


def _domain_mandate(record: StoredTradingMandate) -> TradingMandate:
    payload = record.terms_json
    if not isinstance(payload, dict):
        raise TradingMandateIntegrityError("stored mandate terms must be a JSON object")
    try:
        mandate = TradingMandate(
            mandate_id=str(payload["mandate_id"]),
            workspace_id=str(payload["workspace_id"]),
            strategy_id=str(payload["strategy_id"]),
            strategy_version=str(payload["strategy_version"]),
            instrument_ids=tuple(str(item) for item in payload["instrument_ids"]),
            allowed_sides=tuple(Side(str(item)) for item in payload["allowed_sides"]),
            allowed_order_types=tuple(
                OrderType(str(item)) for item in payload["allowed_order_types"]
            ),
            allowed_time_in_force=tuple(
                str(item) for item in payload["allowed_time_in_force"]
            ),
            quote_currency=str(payload["quote_currency"]),
            max_order_notional=Decimal(
                str(payload["max_order_notional"])
            ),
            max_position_notional=Decimal(str(payload["max_position_notional"])),
            max_gross_exposure=Decimal(str(payload["max_gross_exposure"])),
            max_daily_loss=Decimal(str(payload["max_daily_loss"])),
            max_slippage_bps=Decimal(str(payload["max_slippage_bps"])),
            max_orders_per_day=int(payload["max_orders_per_day"]),
            max_market_data_age_seconds=int(payload["max_market_data_age_seconds"]),
            max_pretrade_age_seconds=int(payload["max_pretrade_age_seconds"]),
            valid_from=_parse_datetime(payload, "valid_from"),
            expires_at=_parse_datetime(payload, "expires_at"),
            approved_by=str(payload["approved_by"]),
            approved_at=_parse_datetime(payload, "approved_at"),
            approved_actor_type=str(payload["approved_actor_type"]),
            revoked_at=_db_utc(record.revoked_at) if record.revoked_at is not None else None,
            account_connection_id=(
                str(payload["account_connection_id"])
                if payload.get("account_connection_id") is not None else None
            ),
            account_credential_fingerprint=(
                str(payload["account_credential_fingerprint"])
                if payload.get("account_credential_fingerprint") is not None else None
            ),
        )
    except (KeyError, TypeError, ValueError, DecimalException) as exc:
        if isinstance(exc, TradingMandateIntegrityError):
            raise
        raise TradingMandateIntegrityError("stored mandate terms failed validation") from exc

    if (
        mandate.mandate_id != record.mandate_id
        or mandate.workspace_id != str(record.workspace_id)
        or mandate.approved_by != str(record.approved_by_user_id)
        or mandate.approved_at != _db_utc(record.approved_at)
        or mandate.fingerprint != record.fingerprint
    ):
        raise TradingMandateIntegrityError("stored mandate fingerprint or approval identity mismatch")
    return mandate


def _event_material(
    *,
    record_id: UUID,
    workspace_id: UUID,
    sequence_number: int,
    event_type: str,
    actor_user_id: UUID,
    occurred_at: datetime,
    payload: dict[str, object],
    previous_hash: str,
) -> dict[str, object]:
    return {
        "record_id": str(record_id),
        "workspace_id": str(workspace_id),
        "sequence_number": sequence_number,
        "event_type": event_type,
        "actor_user_id": str(actor_user_id),
        "occurred_at": _iso(occurred_at),
        "payload": payload,
        "previous_hash": previous_hash,
    }


def _append_event(
    db: Session,
    record: StoredTradingMandate,
    *,
    event_type: str,
    actor_user_id: UUID,
    occurred_at: datetime,
    payload: dict[str, object],
) -> TradingMandateEvent:
    previous = db.scalar(
        select(TradingMandateEvent)
        .where(
            TradingMandateEvent.mandate_record_id == record.id,
            TradingMandateEvent.workspace_id == record.workspace_id,
        )
        .order_by(TradingMandateEvent.sequence_number.desc())
        .limit(1)
        .with_for_update()
    )
    sequence_number = previous.sequence_number + 1 if previous is not None else 1
    previous_hash = previous.event_hash if previous is not None else "0" * 64
    material = _event_material(
        record_id=record.id,
        workspace_id=record.workspace_id,
        sequence_number=sequence_number,
        event_type=event_type,
        actor_user_id=actor_user_id,
        occurred_at=occurred_at,
        payload=payload,
        previous_hash=previous_hash,
    )
    event_hash = hashlib.sha256(_canonical(material).encode("utf-8")).hexdigest()
    event = TradingMandateEvent(
        mandate_record_id=record.id,
        workspace_id=record.workspace_id,
        sequence_number=sequence_number,
        event_type=event_type,
        actor_user_id=actor_user_id,
        occurred_at=occurred_at,
        payload=payload,
        previous_hash=previous_hash,
        event_hash=event_hash,
    )
    db.add(event)
    db.flush()
    return event


def create_trading_mandate(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    mandate: TradingMandate,
) -> StoredTradingMandate:
    """Persist an immutable mandate as an explicit owner/admin approval action."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=ADMIN_ROLES,
    )
    if not isinstance(mandate, TradingMandate):
        raise TypeError("mandate must be a TradingMandate")
    if mandate.workspace_id != str(workspace_id):
        raise ValueError("mandate workspace does not match the route workspace")
    if mandate.approved_by != str(user_id) or mandate.approved_actor_type != "human":
        raise ValueError("mandate approval must identify the authenticated human actor")
    if mandate.revoked_at is not None:
        raise ValueError("a new mandate cannot start in a revoked state")

    record = StoredTradingMandate(
        workspace_id=workspace_id,
        mandate_id=mandate.mandate_id,
        fingerprint=mandate.fingerprint,
        terms_json=_mandate_payload(mandate),
        approved_by_user_id=user_id,
        approved_at=mandate.approved_at,
    )
    db.add(record)
    db.flush()
    _append_event(
        db,
        record,
        event_type="approved",
        actor_user_id=user_id,
        occurred_at=mandate.approved_at,
        payload={
            "mandate_id": mandate.mandate_id,
            "fingerprint": mandate.fingerprint,
            "approval": "explicit_human_confirmation",
        },
    )
    return record


def list_trading_mandates(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    limit: int = 50,
) -> list[StoredTradingMandate]:
    """List mandates after checking current workspace membership."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=READ_ROLES,
    )
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    return list(db.scalars(
        select(StoredTradingMandate)
        .where(StoredTradingMandate.workspace_id == workspace_id)
        .order_by(StoredTradingMandate.created_at.desc(), StoredTradingMandate.id.desc())
        .limit(limit)
    ).all())


def get_trading_mandate(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    mandate_id: str,
) -> StoredTradingMandate:
    """Read a mandate only inside a workspace where the caller is a current member."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=READ_ROLES,
    )
    record = db.scalar(
        select(StoredTradingMandate).where(
            StoredTradingMandate.workspace_id == workspace_id,
            StoredTradingMandate.mandate_id == mandate_id,
        )
    )
    if record is None:
        raise TradingMandateNotFound("trading mandate not found")
    return record


def revoke_trading_mandate(
    db: Session,
    *,
    user_id: UUID,
    workspace_id: UUID,
    mandate_id: str,
    reason: str,
    now: datetime,
) -> StoredTradingMandate:
    """Permanently revoke one mandate and append the revocation event atomically."""
    require_workspace_role(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        allowed_roles=ADMIN_ROLES,
    )
    revoked_at = _utc(now, "now")
    normalized_reason = reason.strip()
    if not normalized_reason or len(normalized_reason) > 500:
        raise ValueError("revocation reason must contain 1-500 characters")

    record = db.scalar(
        select(StoredTradingMandate)
        .where(
            StoredTradingMandate.workspace_id == workspace_id,
            StoredTradingMandate.mandate_id == mandate_id,
        )
        .with_for_update()
    )
    if record is None:
        raise TradingMandateNotFound("trading mandate not found")
    if record.revoked_at is not None:
        raise TradingMandateAlreadyRevoked("trading mandate is already revoked")
    mandate = _domain_mandate(record)
    if revoked_at < mandate.approved_at:
        raise ValueError("revocation time cannot precede mandate approval")

    record.revoked_at = revoked_at
    record.revoked_by_user_id = user_id
    record.revocation_reason = normalized_reason
    _append_event(
        db,
        record,
        event_type="revoked",
        actor_user_id=user_id,
        occurred_at=revoked_at,
        payload={
            "mandate_id": mandate_id,
            "fingerprint": mandate.fingerprint,
            "reason": normalized_reason,
        },
    )
    db.flush()
    return record


def verify_trading_mandate_audit(
    db: Session,
    *,
    record: StoredTradingMandate,
) -> bool:
    """Verify stored mandate terms and the complete approval/revocation hash chain."""
    try:
        mandate = _domain_mandate(record)
        events = list(db.scalars(
            select(TradingMandateEvent)
            .where(
                TradingMandateEvent.mandate_record_id == record.id,
                TradingMandateEvent.workspace_id == record.workspace_id,
            )
            .order_by(TradingMandateEvent.sequence_number.asc())
        ).all())
        expected_types = ["approved", "revoked"] if record.revoked_at is not None else ["approved"]
        if [event.event_type for event in events] != expected_types:
            return False
        previous_hash = "0" * 64
        for expected_sequence, event in enumerate(events, start=1):
            if not isinstance(event.payload, dict):
                return False
            if event.sequence_number != expected_sequence or event.previous_hash != previous_hash:
                return False
            material = _event_material(
                record_id=event.mandate_record_id,
                workspace_id=event.workspace_id,
                sequence_number=event.sequence_number,
                event_type=event.event_type,
                actor_user_id=event.actor_user_id,
                occurred_at=event.occurred_at,
                payload=event.payload,
                previous_hash=event.previous_hash,
            )
            expected_hash = hashlib.sha256(_canonical(material).encode("utf-8")).hexdigest()
            if event.event_hash != expected_hash:
                return False
            if event.event_type == "approved":
                if (
                    event.actor_user_id != record.approved_by_user_id
                    or _db_utc(event.occurred_at) != _db_utc(record.approved_at)
                    or event.payload.get("mandate_id") != record.mandate_id
                    or event.payload.get("fingerprint") != mandate.fingerprint
                ):
                    return False
            elif event.event_type == "revoked":
                if (
                    record.revoked_at is None
                    or event.actor_user_id != record.revoked_by_user_id
                    or _db_utc(event.occurred_at) != _db_utc(record.revoked_at)
                    or event.payload.get("reason") != record.revocation_reason
                ):
                    return False
            else:
                return False
            previous_hash = event.event_hash
        return True
    except (TradingMandateIntegrityError, TypeError, ValueError, KeyError):
        return False
