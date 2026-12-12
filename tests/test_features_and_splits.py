from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.research.features import FEATURE_NAMES, build_supervised_samples
from atlas_quant.research.splits import split_chronologically


def make_bars(count: int = 260) -> list[MarketBar]:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    prices = []
    close = 100.0
    for index in range(count):
        close *= 1.002 if (index // 40) % 2 == 0 else 0.998
        prices.append(close)
    bars = []
    for index, price in enumerate(prices):
        value = Decimal(f"{price:.8f}")
        bars.append(MarketBar(
            instrument_id="TEST-EQUITY", asset_class=AssetClass.EQUITY,
            venue="TEST_EXCHANGE", timestamp=start + timedelta(days=index),
            timeframe="1d", open=value, high=value * Decimal("1.01"),
            low=value * Decimal("0.99"), close=value, volume=Decimal("1000"),
            volume_unit="shares", currency="USD", volume_type=VolumeType.TRADED,
            source="test_fixture", adjustment="unadjusted",
        ))
    return bars


def test_features_only_use_information_through_decision_bar():
    bars = make_bars()
    original = build_supervised_samples(bars)
    changed = list(bars)
    changed[200] = replace(
        changed[200], close=changed[200].close * Decimal("1.5"),
        high=changed[200].high * Decimal("1.5"),
    )
    changed_samples = build_supervised_samples(changed)
    original_row = next(row for row in original if row.timestamp == bars[150].timestamp)
    changed_row = next(row for row in changed_samples if row.timestamp == bars[150].timestamp)
    assert original_row.features == changed_row.features
    assert set(original_row.features) == set(FEATURE_NAMES)


def test_forward_label_is_separate_from_features():
    bars = make_bars()
    samples = build_supervised_samples(bars, lookback=20, horizon=1)
    row = next(item for item in samples if item.timestamp == bars[100].timestamp)
    assert row.label_end_timestamp == bars[101].timestamp
    assert row.forward_return == pytest.approx(float(bars[101].close / bars[100].close - 1))


def test_chronological_split_purges_boundary_labels():
    samples = build_supervised_samples(make_bars())
    split = split_chronologically(samples)
    assert split.train[-1].label_end_timestamp < split.validation[0].timestamp
    assert split.validation[-1].label_end_timestamp < split.test[0].timestamp
    assert split.purged_train >= 1
    assert split.purged_validation >= 1
    assert split.train[-1].timestamp < split.validation[0].timestamp < split.test[0].timestamp


def test_split_rejects_unordered_samples():
    samples = build_supervised_samples(make_bars())
    samples[0], samples[1] = samples[1], samples[0]
    with pytest.raises(ValueError, match="strictly chronological"):
        split_chronologically(samples)


def test_feature_builder_rejects_insufficient_history():
    with pytest.raises(ValueError, match="not enough bars"):
        build_supervised_samples(make_bars(21))


def test_horizon_must_be_positive():
    with pytest.raises(ValueError, match="at least one"):
        build_supervised_samples(make_bars(), horizon=0)
