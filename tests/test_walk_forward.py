from datetime import UTC, datetime, timedelta
from decimal import Decimal
from importlib.util import find_spec
import math

import pytest

from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.research.features import build_supervised_samples
from atlas_quant.research.splits import split_walk_forward
from atlas_quant.research.walk_forward import (
    WalkForwardLightGBMConfig,
    run_walk_forward_lightgbm_experiment,
)


def make_bars(count: int = 360) -> list[MarketBar]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    close = 100.0
    bars = []
    for index in range(count):
        phase = (index // 35) % 4
        drift = (0.002, -0.0015, 0.0012, -0.0008)[phase]
        shock = ((index * 17) % 11 - 5) * 0.0007
        close *= 1 + drift + shock
        value = Decimal(f"{close:.8f}")
        bars.append(MarketBar(
            instrument_id="SIM-WALK-FORWARD", asset_class=AssetClass.EQUITY,
            venue="SYNTHETIC_TEST", timestamp=start + timedelta(days=index),
            timeframe="1d", open=value, high=value * Decimal("1.01"),
            low=value * Decimal("0.99"), close=value, volume=Decimal("10000"),
            volume_unit="synthetic_units", currency="USD",
            volume_type=VolumeType.TRADED, source="synthetic_test_only",
            adjustment="unadjusted_synthetic",
        ))
    return bars


def test_walk_forward_splits_expand_training_and_keep_test_labels_disjoint():
    samples = build_supervised_samples(make_bars(), horizon=3)
    folds = split_walk_forward(samples)
    assert len(folds) >= 2

    combined_test_timestamps = []
    for index, fold in enumerate(folds):
        assert fold.train[-1].label_end_timestamp < fold.validation[0].timestamp
        assert fold.validation[-1].label_end_timestamp < fold.test[0].timestamp
        assert len(fold.train) >= 20
        assert len(fold.validation) >= 5
        assert len(fold.test) >= 5
        combined_test_timestamps.extend(sample.timestamp for sample in fold.test)
        if index:
            previous = folds[index - 1]
            assert len(fold.train) > len(previous.train)
            assert previous.test[-1].label_end_timestamp < fold.test[0].timestamp

    assert combined_test_timestamps == sorted(set(combined_test_timestamps))
    assert all(fold.purged_test > 0 for fold in folds[:-1])


def test_walk_forward_rejects_ratios_that_cannot_form_multiple_folds():
    samples = build_supervised_samples(make_bars())
    with pytest.raises(ValueError, match="sum to less than 1"):
        split_walk_forward(
            samples,
            initial_train_ratio=0.70,
            validation_ratio=0.20,
            test_ratio=0.10,
        )


def test_walk_forward_rejects_unordered_samples():
    samples = build_supervised_samples(make_bars())
    samples[0], samples[1] = samples[1], samples[0]
    with pytest.raises(ValueError, match="strictly chronological"):
        split_walk_forward(samples)


@pytest.mark.skipif(find_spec("lightgbm") is None, reason="install the optional research extra")
def test_walk_forward_lightgbm_reports_pooled_oos_metrics_and_baseline():
    result = run_walk_forward_lightgbm_experiment(
        make_bars(),
        WalkForwardLightGBMConfig(
            num_boost_round=30,
            early_stopping_rounds=5,
            min_data_in_leaf=5,
            seed=13,
        ),
    )
    evaluation = result["evaluation"]
    assert result["research_only"] is True
    assert evaluation["fold_count"] >= 2
    assert evaluation["test_windows_are_disjoint"] is True
    assert evaluation["test_label_intervals_are_disjoint"] is True
    assert result["execution"].startswith("none;")
    assert result["model"]["library"] == "LightGBM"
    for model_key in ("lightgbm", "training_rate_baseline"):
        metrics = result["out_of_sample_metrics"][model_key]
        assert all(math.isfinite(value) for value in metrics.values())
        assert 0 <= metrics["accuracy_at_0_5"] <= 1
        assert 0 <= metrics["brier_score"] <= 1
    assert len(result["folds"]) == evaluation["fold_count"]
