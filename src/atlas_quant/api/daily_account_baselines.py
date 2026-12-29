"""Scheduled, immutable UTC-day equity baselines for qualified exchange accounts."""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from atlas_quant.api.database import get_session
from atlas_quant.api.exchange_connections import (
    _build_testnet_risk_valuation_evidence,
    _clients_for,
    _decrypt_connection,
    _encryption_key,
    _read_account_snapshot,
    _spot_symbol_universe_from_snapshot,
    _verify_exchange_permissions,
)
from atlas_quant.api.models import (
    StoredDailyAccountBaseline,
    StoredExchangeAccountSnapshot,
    StoredExchangeConnection,
)
from atlas_quant.api.settings import Settings
from atlas_quant.execution.binance_readonly import BinanceReadOnlyError, BinanceSpotClient

logger = logging.getLogger(__name__)

router = APIRouter(tags=["scheduled-risk-history"])

DAILY_BASELINE_WINDOW = timedelta(minutes=5)


def _utc_now() -> datetime:
    """Return the host clock in UTC; isolated for deterministic scheduler tests."""
    return datetime.now(UTC)


def _utc_window_for(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=UTC)
    return start, start + DAILY_BASELINE_WINDOW


def _is_in_daily_baseline_window(observed_at: datetime, *, day: date) -> bool:
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        return False
    start, end = _utc_window_for(day)
    observed_utc = observed_at.astimezone(UTC)
    return start <= observed_utc < end


def _valid_non_negative_decimal(value: object) -> str | None:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not parsed.is_finite() or parsed < 0:
        return None
    return format(parsed, "f")


def _snapshot_hash(
    *,
    workspace_id: object,
    connection_id: object,
    exchange: str,
    captured_at: datetime,
    payload: dict[str, object],
) -> str:
    canonical = json.dumps(
        {
            "workspace_id": str(workspace_id),
            "connection_id": str(connection_id),
            "exchange": exchange,
            "captured_at": captured_at.isoformat(),
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _baseline_hash(
    *,
    workspace_id: object,
    connection_id: object,
    source_snapshot_id: object,
    exchange: str,
    utc_date: date,
    baseline_at: datetime,
    credential_fingerprint: str,
    source_snapshot_hash: str,
    quote_currency: str,
    total_equity: str,
    gross_exposure: str,
) -> str:
    canonical = json.dumps(
        {
            "workspace_id": str(workspace_id),
            "connection_id": str(connection_id),
            "source_snapshot_id": str(source_snapshot_id),
            "exchange": exchange,
            "environment": "testnet",
            "utc_date": utc_date.isoformat(),
            "baseline_at": baseline_at.isoformat(),
            "credential_fingerprint": credential_fingerprint,
            "source_snapshot_hash": source_snapshot_hash,
            "quote_currency": quote_currency,
            "total_equity": total_equity,
            "gross_exposure": gross_exposure,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _capture_connection_baseline(
    db: Session,
    *,
    record: StoredExchangeConnection,
    key: bytes,
    utc_day: date,
    scheduled_at: datetime,
) -> str:
    """Capture one Testnet snapshot and persist a baseline only on complete evidence."""
    credentials = _decrypt_connection(record, key=key)
    if credentials.get("api_environment", "production") != "testnet":
        return "ignored_non_testnet"

    clients = _clients_for(record.exchange, credentials)
    if not isinstance(clients.account, BinanceSpotClient):
        return "ignored_unsupported_provider"

    _verify_exchange_permissions(record.exchange, clients)
    snapshot = _read_account_snapshot(
        record.exchange,
        clients,
        include_raw_binance_account=True,
    )
    raw_account = snapshot.pop("_raw_account", None)
    account_observed_at = snapshot.pop("_account_observed_at", None)

    risk_valuation: dict[str, object]
    spot_symbol_universe: dict[str, tuple[str, str]] | None = None
    if not isinstance(account_observed_at, datetime) or not _is_in_daily_baseline_window(
        account_observed_at,
        day=utc_day,
    ):
        risk_valuation = {
            "status": "unavailable",
            "reason_code": "account_observation_outside_utc_baseline_window",
        }
    elif not isinstance(raw_account, dict):
        risk_valuation = {
            "status": "unavailable",
            "reason_code": "signed_account_evidence_unavailable",
        }
    else:
        try:
            # Capture the complete current Spot symbol universe beside the daily
            # account snapshot. This is a point-in-time registry seed for later
            # activity reconciliation; it is not by itself proof that no market
            # was listed and delisted between registry observations.
            spot_symbol_universe = _spot_symbol_universe_from_snapshot(snapshot)
            risk_valuation = _build_testnet_risk_valuation_evidence(
                raw_account,
                clients.account,
                connection_id=record.id,
                credential_fingerprint_value=record.credential_fingerprint,
                account_observed_at=account_observed_at,
                captured_at=account_observed_at,
            )
        except BinanceReadOnlyError:
            risk_valuation = {
                "status": "unavailable",
                "reason_code": (
                    "spot_symbol_universe_unavailable"
                    if spot_symbol_universe is None
                    else "spot_mark_data_unavailable"
                ),
            }
        except (TypeError, ValueError):
            risk_valuation = {
                "status": "unavailable",
                "reason_code": "account_valuation_rejected",
            }

    snapshot_payload: dict[str, object] = {
        "environment": snapshot.get("environment", "testnet"),
        "account_scope": snapshot["account_scope"],
        "assets": snapshot["assets"],
        "open_orders": snapshot["open_orders"],
        "activity_read_available": snapshot.get("activity_read_available", False),
        "spot_symbol_universe": [
            {"symbol": symbol, "base_asset": pair[0], "quote_asset": pair[1]}
            for symbol, pair in sorted((spot_symbol_universe or {}).items())
        ],
        "risk_valuation": risk_valuation,
        "capture_kind": "scheduled_utc_daily_baseline",
    }
    snapshot_captured_at = (
        account_observed_at.astimezone(UTC)
        if isinstance(account_observed_at, datetime)
        and account_observed_at.tzinfo is not None
        and account_observed_at.utcoffset() is not None
        else scheduled_at
    )
    snapshot_row = StoredExchangeAccountSnapshot(
        workspace_id=record.workspace_id,
        connection_id=record.id,
        exchange=record.exchange,
        captured_at=snapshot_captured_at,
        payload=snapshot_payload,
        content_hash=_snapshot_hash(
            workspace_id=record.workspace_id,
            connection_id=record.id,
            exchange=record.exchange,
            captured_at=snapshot_captured_at,
            payload=snapshot_payload,
        ),
    )
    db.add(snapshot_row)
    db.flush()

    if risk_valuation.get("status") != "available":
        record.last_synced_at = snapshot_captured_at
        return "valuation_unavailable"

    if not isinstance(account_observed_at, datetime):
        return "valuation_unavailable"

    checked_at_value = risk_valuation.get("valuation_checked_at")
    try:
        valuation_checked_at = (
            datetime.fromisoformat(checked_at_value)
            if isinstance(checked_at_value, str)
            else None
        )
    except ValueError:
        valuation_checked_at = None

    total_equity = _valid_non_negative_decimal(risk_valuation.get("total_equity"))
    gross_exposure = _valid_non_negative_decimal(risk_valuation.get("gross_exposure"))
    quote_currency = risk_valuation.get("quote_currency")
    if (
        total_equity is None
        or gross_exposure is None
        or not isinstance(quote_currency, str)
        or not quote_currency
        or not isinstance(valuation_checked_at, datetime)
        or valuation_checked_at.tzinfo is None
        or valuation_checked_at.utcoffset() is None
        or not _is_in_daily_baseline_window(account_observed_at, day=utc_day)
        or not _is_in_daily_baseline_window(valuation_checked_at, day=utc_day)
        or account_observed_at.astimezone(UTC).date() != utc_day
        or abs(
            (
                valuation_checked_at.astimezone(UTC)
                - account_observed_at.astimezone(UTC)
            ).total_seconds()
        ) > 60
    ):
        risk_valuation["status"] = "unavailable"
        risk_valuation["reason_code"] = "daily_baseline_evidence_rejected"
        record.last_synced_at = snapshot_captured_at
        # Keep the snapshot hash consistent with the final persisted payload.
        snapshot_row.payload = snapshot_payload
        snapshot_row.content_hash = _snapshot_hash(
            workspace_id=record.workspace_id,
            connection_id=record.id,
            exchange=record.exchange,
            captured_at=snapshot_captured_at,
            payload=snapshot_payload,
        )
        return "valuation_unavailable"

    baseline_at = valuation_checked_at.astimezone(UTC)
    baseline_hash = _baseline_hash(
        workspace_id=record.workspace_id,
        connection_id=record.id,
        source_snapshot_id=snapshot_row.id,
        exchange=record.exchange,
        utc_date=utc_day,
        baseline_at=baseline_at,
        credential_fingerprint=record.credential_fingerprint,
        source_snapshot_hash=snapshot_row.content_hash,
        quote_currency=quote_currency,
        total_equity=total_equity,
        gross_exposure=gross_exposure,
    )
    db.add(
        StoredDailyAccountBaseline(
            workspace_id=record.workspace_id,
            connection_id=record.id,
            source_snapshot_id=snapshot_row.id,
            exchange=record.exchange,
            environment="testnet",
            utc_date=utc_day,
            baseline_at=baseline_at,
            credential_fingerprint=record.credential_fingerprint,
            source_snapshot_hash=snapshot_row.content_hash,
            quote_currency=quote_currency,
            total_equity=total_equity,
            gross_exposure=gross_exposure,
            content_hash=baseline_hash,
        )
    )
    record.last_synced_at = snapshot_captured_at
    return "baseline_created"


@router.get("/api/cron/daily-account-baselines")
def capture_daily_account_baselines(
    request: Request,
    db: Annotated[Session, Depends(get_session)],
) -> dict[str, object]:
    """Capture a UTC-day baseline when called by an authorized precision scheduler."""
    settings: Settings = request.app.state.settings
    configured_secret = settings.cron_secret
    if configured_secret is None:
        raise HTTPException(
            status_code=503,
            detail={"code": "cron_secret_not_configured"},
        )

    expected_authorization = f"Bearer {configured_secret.get_secret_value()}"
    supplied_authorization = request.headers.get("authorization", "")
    if not secrets.compare_digest(supplied_authorization, expected_authorization):
        raise HTTPException(status_code=401, detail={"code": "cron_unauthorized"})

    scheduled_at = _utc_now()
    utc_day = scheduled_at.date()
    window_start, window_end = _utc_window_for(utc_day)
    if not window_start <= scheduled_at < window_end:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "daily_baseline_window_closed",
                "utc_date": utc_day.isoformat(),
                "window_ends_at": window_end.isoformat(),
            },
        )

    key = _encryption_key(settings)
    records = db.scalars(
        select(StoredExchangeConnection)
        .where(
            StoredExchangeConnection.exchange == "binance_spot",
            StoredExchangeConnection.status == "connected",
            StoredExchangeConnection.credential_ciphertext.is_not(None),
        )
        .order_by(StoredExchangeConnection.created_at, StoredExchangeConnection.id)
    ).all()

    counts = {
        "baseline_created": 0,
        "valuation_unavailable": 0,
        "already_captured": 0,
        "credential_identity_mismatch": 0,
        "ignored_non_testnet": 0,
        "ignored_unsupported_provider": 0,
        "failed": 0,
    }

    for record in records:
        existing = db.scalar(
            select(StoredDailyAccountBaseline).where(
                StoredDailyAccountBaseline.connection_id == record.id,
                StoredDailyAccountBaseline.utc_date == utc_day,
            )
        )
        if existing is not None:
            if secrets.compare_digest(
                existing.credential_fingerprint,
                record.credential_fingerprint,
            ):
                counts["already_captured"] += 1
            else:
                counts["credential_identity_mismatch"] += 1
            continue

        try:
            result = _capture_connection_baseline(
                db,
                record=record,
                key=key,
                utc_day=utc_day,
                scheduled_at=scheduled_at,
            )
            db.commit()
            counts[result] += 1
        except IntegrityError:
            db.rollback()
            winner = db.scalar(
                select(StoredDailyAccountBaseline).where(
                    StoredDailyAccountBaseline.connection_id == record.id,
                    StoredDailyAccountBaseline.utc_date == utc_day,
                )
            )
            if winner is None:
                raise
            counts["already_captured"] += 1
        except Exception as exc:
            db.rollback()
            logger.warning(
                "Daily baseline capture failed for connection %s (%s)",
                record.id,
                type(exc).__name__,
            )
            counts["failed"] += 1

    return {
        "status": "completed",
        "utc_date": utc_day.isoformat(),
        "capture_window": {
            "starts_at": window_start.isoformat(),
            "ends_at": window_end.isoformat(),
        },
        "connections_seen": len(records),
        **counts,
        "daily_loss_status": "not_established",
        "activity_coverage_status": "not_established",
    }
