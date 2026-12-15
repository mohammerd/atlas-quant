"""Supervised, read-only forward observation for equity research.

This module records provider snapshots and shadow strategy target weights. It
never creates paper orders, invokes Shariah approvals, or touches the ledger.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from atlas_quant.data.validation import validate_bars
from atlas_quant.models import AssetClass, MarketBar
from atlas_quant.research.strategies import LongOnlyStrategy


SCHEMA_VERSION = "atlas.paper-observation-event.v1"
ZERO_HASH = "0" * 64
MIN_POLL_INTERVAL_SECONDS = 300
MAX_POLL_COUNT = 100


@dataclass(frozen=True, slots=True)
class ObservationLogVerification:
    valid: bool
    event_count: int
    last_event_hash: str | None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ObservationSessionSummary:
    session_id: str
    status: str
    record_path: str
    started_at: datetime
    ended_at: datetime
    polls_completed: int
    baseline_bar_count: int
    forward_bars_confirmed: int
    strategy_observations: int
    provisional_bars_seen: int
    bar_revisions: int
    provider_errors: int
    rejected_snapshots: int
    hash_chain_verified: bool
    final_event_hash: str | None

    def to_payload(self) -> dict[str, object]:
        return {
            "session_id": self.session_id,
            "status": self.status,
            "record_path": self.record_path,
            "started_at": self.started_at.astimezone(UTC).isoformat(),
            "ended_at": self.ended_at.astimezone(UTC).isoformat(),
            "polls_completed": self.polls_completed,
            "baseline_bar_count": self.baseline_bar_count,
            "forward_bars_confirmed": self.forward_bars_confirmed,
            "strategy_observations": self.strategy_observations,
            "provisional_bars_seen": self.provisional_bars_seen,
            "bar_revisions": self.bar_revisions,
            "provider_errors": self.provider_errors,
            "rejected_snapshots": self.rejected_snapshots,
            "hash_chain_verified": self.hash_chain_verified,
            "final_event_hash": self.final_event_hash,
            "execution": "none",
            "orders_created": 0,
            "shariah_review": "not_evaluated",
            "data_rights": "unverified",
        }


def _utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _timestamp_text(value: datetime) -> str:
    return _utc(value, "timestamp").isoformat()


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _safe_session_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", value):
        raise ValueError("session_id must be 1-80 safe filename characters")
    if value in {".", ".."}:
        raise ValueError("session_id is not a valid identifier")
    return value


def bar_payload(bar: MarketBar) -> dict[str, object]:
    """Return a stable, JSON-safe representation of one canonical market bar."""
    return {
        "instrument_id": bar.instrument_id,
        "asset_class": bar.asset_class.value,
        "venue": bar.venue,
        "timestamp": _timestamp_text(bar.timestamp),
        "timeframe": bar.timeframe,
        "open": str(bar.open),
        "high": str(bar.high),
        "low": str(bar.low),
        "close": str(bar.close),
        "volume": str(bar.volume),
        "volume_unit": bar.volume_unit,
        "currency": bar.currency,
        "volume_type": bar.volume_type.value,
        "source": bar.source,
        "adjustment": bar.adjustment,
    }


def _bar_key(bar: MarketBar) -> str:
    return "|".join((
        bar.instrument_id,
        bar.venue,
        bar.timeframe,
        _timestamp_text(bar.timestamp),
    ))


def _bar_hash(bar: MarketBar) -> str:
    return hashlib.sha256(_canonical_json(bar_payload(bar)).encode("utf-8")).hexdigest()


def _validated_equity_snapshot(bars: Sequence[MarketBar]) -> list[MarketBar]:
    snapshot = list(bars)
    if not snapshot:
        raise ValueError("provider returned no equity bars")
    first = snapshot[0]
    if first.asset_class is not AssetClass.EQUITY:
        raise ValueError("forward equity observation accepts equity data only")
    if first.timeframe != "1d":
        raise ValueError("forward equity observation requires daily bars")
    for bar in snapshot:
        if (
            bar.instrument_id,
            bar.asset_class,
            bar.venue,
            bar.timeframe,
            bar.currency,
            bar.source,
            bar.adjustment,
        ) != (
            first.instrument_id,
            first.asset_class,
            first.venue,
            first.timeframe,
            first.currency,
            first.source,
            first.adjustment,
        ):
            raise ValueError("provider snapshot must contain one consistent equity series")
    report = validate_bars(snapshot)
    if not report.is_valid:
        codes = ", ".join(sorted({issue.code for issue in report.issues}))
        raise ValueError(f"provider snapshot failed canonical validation: {codes}")
    return snapshot


class ObservationLog:
    """Exclusive-create JSONL event log with a SHA-256 hash chain."""

    def __init__(self, path: str | Path, session_id: str, provider: str) -> None:
        self.path = Path(path)
        self.session_id = _safe_session_id(session_id)
        if not provider.strip():
            raise ValueError("provider must not be empty")
        self.provider = provider
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink() or self.path.exists():
            raise FileExistsError(f"observation log already exists: {self.path.name}")
        self._handle = self.path.open("x", encoding="utf-8", newline="\n")
        self._sequence = 0
        self._previous_hash = ZERO_HASH
        self._closed = False

    @property
    def last_event_hash(self) -> str | None:
        return None if self._sequence == 0 else self._previous_hash

    def append(
        self,
        event_type: str,
        observed_at: datetime,
        payload: dict[str, object],
    ) -> str:
        if self._closed:
            raise RuntimeError("observation log is closed")
        if not event_type.strip():
            raise ValueError("event_type must not be empty")
        self._sequence += 1
        event: dict[str, object] = {
            "schema": SCHEMA_VERSION,
            "session_id": self.session_id,
            "sequence": self._sequence,
            "event_type": event_type,
            "observed_at": _timestamp_text(observed_at),
            "provider": self.provider,
            "previous_event_hash": self._previous_hash,
            "payload": payload,
        }
        event_hash = hashlib.sha256(_canonical_json(event).encode("utf-8")).hexdigest()
        record = {**event, "event_hash": event_hash}
        self._handle.write(_canonical_json(record) + "\n")
        self._handle.flush()
        os.fsync(self._handle.fileno())
        self._previous_hash = event_hash
        return event_hash

    def close(self) -> None:
        if self._closed:
            return
        self._handle.flush()
        os.fsync(self._handle.fileno())
        self._handle.close()
        self._closed = True


def verify_observation_log(path: str | Path) -> ObservationLogVerification:
    """Verify sequence, session identity and every link in an observation log."""
    source = Path(path)
    try:
        lines = source.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return ObservationLogVerification(False, 0, None, type(exc).__name__)
    if not lines:
        return ObservationLogVerification(False, 0, None, "empty_log")

    previous_hash = ZERO_HASH
    session_id: str | None = None
    count = 0
    for line_number, line in enumerate(lines, start=1):
        try:
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError("event_not_object")
            event_hash = record.pop("event_hash")
            if record.get("schema") != SCHEMA_VERSION:
                raise ValueError("unsupported_schema")
            if record.get("sequence") != line_number:
                raise ValueError("sequence_mismatch")
            if record.get("previous_event_hash") != previous_hash:
                raise ValueError("previous_hash_mismatch")
            current_session = record.get("session_id")
            if not isinstance(current_session, str):
                raise ValueError("missing_session_id")
            if session_id is None:
                session_id = current_session
            elif current_session != session_id:
                raise ValueError("session_id_mismatch")
            expected_hash = hashlib.sha256(
                _canonical_json(record).encode("utf-8")
            ).hexdigest()
            if not isinstance(event_hash, str) or event_hash != expected_hash:
                raise ValueError("event_hash_mismatch")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            return ObservationLogVerification(
                False,
                count,
                previous_hash if count else None,
                f"line_{line_number}:{exc}",
            )
        previous_hash = event_hash
        count += 1

    return ObservationLogVerification(True, count, previous_hash)


def run_forward_equity_observation(
    fetch_bars: Callable[[], Sequence[MarketBar]],
    strategy: LongOnlyStrategy,
    *,
    record_path: str | Path,
    session_id: str,
    polls: int,
    poll_interval_seconds: int,
    provider: str = "alpha_vantage_daily_equity",
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> ObservationSessionSummary:
    """Capture a supervised equity observation session and shadow target weights.

    The first poll creates a historical baseline only. A later daily bar is
    treated as evidence that the prior provider bar has rolled forward; only
    newly observed bars with a later provider bar are eligible for a shadow
    strategy evaluation. No order, fill, Shariah decision or risk approval is
    created by this function.
    """
    if not isinstance(polls, int) or isinstance(polls, bool) or not 2 <= polls <= MAX_POLL_COUNT:
        raise ValueError(f"polls must be between 2 and {MAX_POLL_COUNT}")
    if (
        not isinstance(poll_interval_seconds, int)
        or isinstance(poll_interval_seconds, bool)
        or not MIN_POLL_INTERVAL_SECONDS <= poll_interval_seconds <= 604800
    ):
        raise ValueError(
            "poll_interval_seconds must be between 300 and 604800 seconds"
        )
    now = clock or (lambda: datetime.now(UTC))
    pause = sleep or time.sleep
    started_at = _utc(now(), "clock")
    log = ObservationLog(record_path, session_id, provider)

    baseline_latest: datetime | None = None
    baseline_identity: tuple[str, ...] | None = None
    baseline_count = 0
    known_hashes: dict[str, str] = {}
    provisional_seen: set[str] = set()
    confirmed_seen: set[str] = set()
    polls_completed = 0
    forward_confirmed = 0
    strategy_observations = 0
    provisional_count = 0
    revisions = 0
    provider_errors = 0
    rejected_snapshots = 0
    session_status = "completed"

    log.append(
        "session_started",
        started_at,
        {
            "mode": "read_only_forward_observation",
            "timeframe": "1d",
            "polls_requested": polls,
            "poll_interval_seconds": poll_interval_seconds,
            "execution": "none",
            "orders_created": 0,
            "shariah_review": "not_evaluated",
            "data_rights": "unverified",
            "corporate_action_review": "not_assessed",
        },
    )

    try:
        for poll_number in range(1, polls + 1):
            poll_at = _utc(now(), "clock")
            confirmed_this_poll = 0
            provisional_this_poll = 0
            revision_this_poll = 0
            poll_state = "ok"
            try:
                bars = _validated_equity_snapshot(fetch_bars())
                snapshot_identity = (
                    bars[0].instrument_id,
                    bars[0].asset_class.value,
                    bars[0].venue,
                    bars[0].timeframe,
                    bars[0].currency,
                    bars[0].source,
                    bars[0].adjustment,
                )
                if (
                    baseline_identity is not None
                    and snapshot_identity != baseline_identity
                ):
                    raise ValueError(
                        "provider instrument, venue, currency, timeframe or adjustment changed between polls"
                    )
                if any(_utc(bar.timestamp, "bar.timestamp") > poll_at for bar in bars):
                    raise ValueError("provider snapshot contains a future-dated daily bar")
            except KeyboardInterrupt:
                raise
            except ValueError as exc:
                rejected_snapshots += 1
                poll_state = "rejected"
                log.append(
                    "poll_rejected",
                    poll_at,
                    {
                        "poll_number": poll_number,
                        "reason": "equity_snapshot_validation_failed",
                        "error_type": type(exc).__name__,
                    },
                )
            except Exception as exc:
                provider_errors += 1
                poll_state = "provider_error"
                # Do not persist exception text: provider errors can contain URL query data.
                log.append(
                    "poll_error",
                    poll_at,
                    {
                        "poll_number": poll_number,
                        "reason": "provider_request_failed",
                        "error_type": type(exc).__name__,
                    },
                )
            else:
                latest_timestamp = _utc(bars[-1].timestamp, "bar.timestamp")
                snapshot_payloads = [bar_payload(bar) for bar in bars]
                snapshot_hash = hashlib.sha256(
                    _canonical_json(snapshot_payloads).encode("utf-8")
                ).hexdigest()

                if baseline_latest is None:
                    baseline_latest = latest_timestamp
                    baseline_identity = snapshot_identity
                    baseline_count = len(bars)
                    known_hashes.update({
                        _bar_key(bar): _bar_hash(bar) for bar in bars
                    })
                    log.append(
                        "baseline_captured",
                        poll_at,
                        {
                            "instrument_id": bars[0].instrument_id,
                            "venue": bars[0].venue,
                            "currency": bars[0].currency,
                            "source": bars[0].source,
                            "adjustment": bars[0].adjustment,
                            "bar_count": len(bars),
                            "first_bar_at": _timestamp_text(bars[0].timestamp),
                            "latest_bar_at": _timestamp_text(latest_timestamp),
                            "snapshot_sha256": snapshot_hash,
                            "data_rights": "unverified",
                            "corporate_action_review": "not_assessed",
                            "latest_bar_status": "provider_latest_unconfirmed",
                        },
                    )
                else:
                    for index, bar in enumerate(bars):
                        key = _bar_key(bar)
                        timestamp = _utc(bar.timestamp, "bar.timestamp")
                        fingerprint = _bar_hash(bar)
                        previous_fingerprint = known_hashes.get(key)

                        if (
                            previous_fingerprint is not None
                            and previous_fingerprint != fingerprint
                        ):
                            revisions += 1
                            revision_this_poll += 1
                            revision_kind = (
                                "confirmed_bar_revision"
                                if key in confirmed_seen
                                else "provisional_or_baseline_bar_revision"
                            )
                            log.append(
                                "bar_revision",
                                poll_at,
                                {
                                    "revision_kind": revision_kind,
                                    "bar": bar_payload(bar),
                                    "previous_bar_sha256": previous_fingerprint,
                                    "current_bar_sha256": fingerprint,
                                    "notice": (
                                        "Provider history changed after an earlier snapshot; "
                                        "previous observations are retained in this append-only log."
                                    ),
                                },
                            )

                        if (
                            timestamp > baseline_latest
                            and index == len(bars) - 1
                            and key not in provisional_seen
                            and key not in confirmed_seen
                        ):
                            provisional_seen.add(key)
                            provisional_count += 1
                            provisional_this_poll += 1
                            log.append(
                                "provisional_bar_seen",
                                poll_at,
                                {
                                    "bar": bar_payload(bar),
                                    "bar_sha256": fingerprint,
                                    "status": "provider_latest_unconfirmed",
                                    "strategy_evaluated": False,
                                    "execution": "none",
                                },
                            )

                        if (
                            timestamp > baseline_latest
                            and index < len(bars) - 1
                            and key not in confirmed_seen
                        ):
                            history = bars[: index + 1]
                            try:
                                raw_weight = strategy.target_weight(history)
                                if (
                                    isinstance(raw_weight, bool)
                                    or not isinstance(raw_weight, (int, float))
                                    or not math.isfinite(raw_weight)
                                    or not 0.0 <= raw_weight <= 1.0
                                ):
                                    raise ValueError(
                                        "strategy target weight must be finite and between 0 and 1"
                                    )
                                target_weight = str(Decimal(str(raw_weight)))
                            except Exception as exc:
                                log.append(
                                    "strategy_observation_rejected",
                                    poll_at,
                                    {
                                        "bar": bar_payload(bar),
                                        "error_type": type(exc).__name__,
                                        "execution": "none",
                                    },
                                )
                            else:
                                forward_confirmed += 1
                                strategy_observations += 1
                                confirmed_this_poll += 1
                                log.append(
                                    "forward_bar_confirmed",
                                    poll_at,
                                    {
                                        "bar": bar_payload(bar),
                                        "bar_sha256": fingerprint,
                                        "confirmation_basis": (
                                            "provider returned a later daily bar in a subsequent snapshot"
                                        ),
                                        "strategy_name": strategy.name,
                                        "strategy_target_weight": target_weight,
                                        "strategy_output_type": "shadow_observation_not_an_order",
                                        "shariah_review": "not_evaluated",
                                        "risk_gate": "not_evaluated",
                                        "execution": "none",
                                        "orders_created": 0,
                                    },
                                )
                            confirmed_seen.add(key)

                        known_hashes[key] = fingerprint

                    if (
                        confirmed_this_poll == 0
                        and provisional_this_poll == 0
                        and revision_this_poll == 0
                    ):
                        poll_state = "no_new_data"

                log.append(
                    "poll_completed",
                    poll_at,
                    {
                        "poll_number": poll_number,
                        "snapshot_bar_count": len(bars),
                        "snapshot_latest_bar_at": _timestamp_text(latest_timestamp),
                        "snapshot_sha256": snapshot_hash,
                        "forward_bars_confirmed_this_poll": confirmed_this_poll,
                        "provisional_bars_seen_this_poll": provisional_this_poll,
                        "bar_revisions_this_poll": revision_this_poll,
                        "poll_state": poll_state,
                        "orders_created": 0,
                    },
                )

            polls_completed += 1
            if poll_number < polls:
                try:
                    pause(float(poll_interval_seconds))
                except KeyboardInterrupt:
                    session_status = "interrupted"
                    break
    except KeyboardInterrupt:
        session_status = "interrupted"
    finally:
        ended_at = _utc(now(), "clock")
        if session_status != "interrupted":
            if baseline_latest is None:
                session_status = "no_baseline"
            elif provider_errors or rejected_snapshots:
                session_status = "completed_with_errors"
            elif forward_confirmed:
                session_status = "forward_bars_confirmed"
            else:
                session_status = "no_forward_bars_confirmed"
        log.append(
            "session_ended",
            ended_at,
            {
                "status": session_status,
                "polls_completed": polls_completed,
                "baseline_bar_count": baseline_count,
                "forward_bars_confirmed": forward_confirmed,
                "strategy_observations": strategy_observations,
                "provisional_bars_seen": provisional_count,
                "bar_revisions": revisions,
                "provider_errors": provider_errors,
                "rejected_snapshots": rejected_snapshots,
                "orders_created": 0,
                "execution": "none",
            },
        )
        log.close()

    verification = verify_observation_log(record_path)
    return ObservationSessionSummary(
        session_id=_safe_session_id(session_id),
        status=session_status,
        record_path=Path(record_path).as_posix(),
        started_at=started_at,
        ended_at=ended_at,
        polls_completed=polls_completed,
        baseline_bar_count=baseline_count,
        forward_bars_confirmed=forward_confirmed,
        strategy_observations=strategy_observations,
        provisional_bars_seen=provisional_count,
        bar_revisions=revisions,
        provider_errors=provider_errors,
        rejected_snapshots=rejected_snapshots,
        hash_chain_verified=verification.valid,
        final_event_hash=verification.last_event_hash,
    )
