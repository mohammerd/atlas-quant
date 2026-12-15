from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.paper.observation import (
    ObservationLog,
    run_forward_equity_observation,
    verify_observation_log,
)


START = datetime(2026, 1, 5, tzinfo=UTC)


def make_bars(
    count: int,
    *,
    overrides: dict[int, str] | None = None,
) -> list[MarketBar]:
    bars = []
    for index in range(count):
        close = Decimal(overrides[index]) if overrides and index in overrides else Decimal(100 + index)
        bars.append(MarketBar(
            instrument_id="ATLAS-EQUITY-OBS",
            asset_class=AssetClass.EQUITY,
            venue="TEST_PROVIDER",
            timestamp=START + timedelta(days=index),
            timeframe="1d",
            open=close,
            high=close + Decimal("1"),
            low=close - Decimal("1"),
            close=close,
            volume=Decimal("1000"),
            volume_unit="shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="observation_test_fixture",
            adjustment="unadjusted",
        ))
    return bars


class HalfWeightStrategy:
    name = "half_weight_test_strategy"

    def __init__(self) -> None:
        self.history_lengths: list[int] = []

    def target_weight(self, history: list[MarketBar]) -> float:
        self.history_lengths.append(len(history))
        return 0.5


def clock_factory():
    tick = 0

    def clock() -> datetime:
        nonlocal tick
        tick += 1
        return START + timedelta(days=10, seconds=tick)

    return clock


def run_session(
    tmp_path: Path,
    snapshots: list[list[MarketBar]],
    *,
    polls: int | None = None,
    strategy: HalfWeightStrategy | None = None,
):
    queue = iter(snapshots)
    sleep_calls: list[float] = []

    def fetch():
        return next(queue)

    return run_forward_equity_observation(
        fetch,
        strategy or HalfWeightStrategy(),
        record_path=tmp_path / "session.jsonl",
        session_id="test-session",
        polls=polls or len(snapshots),
        poll_interval_seconds=300,
        clock=clock_factory(),
        sleep=lambda seconds: sleep_calls.append(seconds),
    ), sleep_calls


def read_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_forward_observer_uses_first_poll_as_baseline_and_records_only_confirmed_new_bars(
    tmp_path: Path,
) -> None:
    strategy = HalfWeightStrategy()
    summary, sleeps = run_session(
        tmp_path,
        [make_bars(3), make_bars(4), make_bars(5)],
        strategy=strategy,
    )

    events = read_events(tmp_path / "session.jsonl")
    confirmed = [event for event in events if event["event_type"] == "forward_bar_confirmed"]

    assert summary.status == "forward_bars_confirmed"
    assert summary.baseline_bar_count == 3
    assert summary.forward_bars_confirmed == 1
    assert summary.strategy_observations == 1
    assert summary.provisional_bars_seen == 2
    assert summary.hash_chain_verified is True
    assert strategy.history_lengths == [4]
    assert sleeps == [300.0, 300.0]
    assert confirmed[0]["payload"]["bar"]["timestamp"] == (
        START + timedelta(days=3)
    ).isoformat()
    assert confirmed[0]["payload"]["strategy_target_weight"] == "0.5"
    assert confirmed[0]["payload"]["strategy_output_type"] == "shadow_observation_not_an_order"
    assert confirmed[0]["payload"]["execution"] == "none"
    assert all(event["payload"].get("orders_created", 0) == 0 for event in events)
    assert verify_observation_log(tmp_path / "session.jsonl").valid is True


def test_unchanged_provider_snapshots_do_not_create_forward_observations(tmp_path: Path) -> None:
    same = make_bars(3)
    summary, _ = run_session(tmp_path, [same, same, same])

    events = read_events(tmp_path / "session.jsonl")

    assert summary.status == "no_forward_bars_confirmed"
    assert summary.forward_bars_confirmed == 0
    assert summary.strategy_observations == 0
    assert sum(event["event_type"] == "baseline_captured" for event in events) == 1
    assert sum(event["event_type"] == "poll_completed" for event in events) == 3
    assert not any(event["event_type"] == "forward_bar_confirmed" for event in events)


def test_provisional_bar_revisions_are_recorded_before_confirmation(tmp_path: Path) -> None:
    summary, _ = run_session(
        tmp_path,
        [
            make_bars(3),
            make_bars(4, overrides={3: "103"}),
            make_bars(4, overrides={3: "104"}),
            make_bars(5, overrides={3: "104"}),
        ],
    )

    events = read_events(tmp_path / "session.jsonl")
    revisions = [event for event in events if event["event_type"] == "bar_revision"]
    confirmed = [event for event in events if event["event_type"] == "forward_bar_confirmed"]

    assert summary.bar_revisions == 1
    assert len(revisions) == 1
    assert revisions[0]["payload"]["revision_kind"] == "provisional_or_baseline_bar_revision"
    assert len(confirmed) == 1
    assert confirmed[0]["payload"]["bar"]["close"] == "104"


def test_provider_error_is_logged_without_persisting_exception_text_or_secrets(
    tmp_path: Path,
) -> None:
    queue = iter([make_bars(3), RuntimeError("apikey=DO_NOT_WRITE_THIS"), make_bars(3)])

    def fetch():
        item = next(queue)
        if isinstance(item, Exception):
            raise item
        return item

    summary = run_forward_equity_observation(
        fetch,
        HalfWeightStrategy(),
        record_path=tmp_path / "session.jsonl",
        session_id="secret-safe",
        polls=3,
        poll_interval_seconds=300,
        clock=clock_factory(),
        sleep=lambda _: None,
    )

    text = (tmp_path / "session.jsonl").read_text(encoding="utf-8")
    errors = [event for event in read_events(tmp_path / "session.jsonl") if event["event_type"] == "poll_error"]

    assert summary.provider_errors == 1
    assert summary.hash_chain_verified is True
    assert len(errors) == 1
    assert errors[0]["payload"]["error_type"] == "RuntimeError"
    assert "DO_NOT_WRITE_THIS" not in text
    assert "apikey" not in text


def test_non_equity_or_invalid_snapshot_is_rejected_and_fails_closed(tmp_path: Path) -> None:
    valid = make_bars(3)
    invalid = [
        MarketBar(
            instrument_id=bar.instrument_id,
            asset_class=AssetClass.CRYPTO,
            venue=bar.venue,
            timestamp=bar.timestamp,
            timeframe=bar.timeframe,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
            volume_unit=bar.volume_unit,
            currency=bar.currency,
            volume_type=bar.volume_type,
            source=bar.source,
            adjustment=bar.adjustment,
        )
        for bar in valid
    ]
    summary, _ = run_session(tmp_path, [valid, invalid])

    events = read_events(tmp_path / "session.jsonl")

    assert summary.rejected_snapshots == 1
    assert summary.status == "completed_with_errors"
    assert any(event["event_type"] == "poll_rejected" for event in events)
    assert not any(event["event_type"] == "forward_bar_confirmed" for event in events)


def test_provider_series_identity_cannot_change_between_polls(tmp_path: Path) -> None:
    baseline = make_bars(3)
    changed_currency = [replace(bar, currency="EUR") for bar in make_bars(4)]
    summary, _ = run_session(tmp_path, [baseline, changed_currency])

    events = read_events(tmp_path / "session.jsonl")

    assert summary.rejected_snapshots == 1
    assert summary.forward_bars_confirmed == 0
    assert any(event["event_type"] == "poll_rejected" for event in events)


def test_future_dated_provider_bars_are_rejected(tmp_path: Path) -> None:
    future_bars = [
        replace(bar, timestamp=bar.timestamp + timedelta(days=30))
        for bar in make_bars(3)
    ]
    summary, _ = run_session(tmp_path, [future_bars, future_bars])

    assert summary.baseline_bar_count == 0
    assert summary.rejected_snapshots == 2
    assert summary.status == "no_baseline"


def test_observation_log_detects_payload_tampering(tmp_path: Path) -> None:
    path = tmp_path / "tampered.jsonl"
    log = ObservationLog(path, "tamper-test", "test-provider")
    log.append("session_started", START, {"mode": "observation_only"})
    log.append("session_ended", START + timedelta(seconds=1), {"orders_created": 0})
    log.close()

    records = read_events(path)
    records[0]["payload"]["mode"] = "modified"
    path.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )

    verification = verify_observation_log(path)

    assert verification.valid is False
    assert verification.error == "line_1:event_hash_mismatch"


def test_observation_log_refuses_overwrite_and_unsafe_session_identifiers(
    tmp_path: Path,
) -> None:
    path = tmp_path / "session.jsonl"
    first = ObservationLog(path, "safe-session", "test-provider")
    first.close()

    with pytest.raises(FileExistsError):
        ObservationLog(path, "safe-session", "test-provider")
    with pytest.raises(ValueError, match="session_id"):
        ObservationLog(tmp_path / "unsafe.jsonl", "../outside", "test-provider")


@pytest.mark.parametrize(
    ("polls", "interval"),
    [(1, 300), (3, 299), (3, 604801)],
)
def test_observation_limits_are_validated_before_a_log_is_created(
    tmp_path: Path,
    polls: int,
    interval: int,
) -> None:
    with pytest.raises(ValueError):
        run_forward_equity_observation(
            lambda: make_bars(3),
            HalfWeightStrategy(),
            record_path=tmp_path / "invalid.jsonl",
            session_id="invalid-session",
            polls=polls,
            poll_interval_seconds=interval,
            sleep=lambda _: None,
        )
    assert not (tmp_path / "invalid.jsonl").exists()


def test_keyboard_interrupt_writes_a_verifiable_interrupted_session(tmp_path: Path) -> None:
    def stop(_: float) -> None:
        raise KeyboardInterrupt

    summary = run_forward_equity_observation(
        lambda: make_bars(3),
        HalfWeightStrategy(),
        record_path=tmp_path / "interrupted.jsonl",
        session_id="interrupted-session",
        polls=3,
        poll_interval_seconds=300,
        clock=clock_factory(),
        sleep=stop,
    )

    events = read_events(tmp_path / "interrupted.jsonl")
    assert summary.status == "interrupted"
    assert events[-1]["event_type"] == "session_ended"
    assert events[-1]["payload"]["status"] == "interrupted"
    assert summary.hash_chain_verified is True
