from datetime import UTC, datetime, timedelta
from decimal import Decimal
from importlib.util import find_spec
import math

import pytest

from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.research.lightgbm_experiment import (
    LightGBMExperimentConfig,
    run_lightgbm_experiment,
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
            instrument_id="SIM-TEST", asset_class=AssetClass.EQUITY,
            venue="SYNTHETIC_TEST", timestamp=start + timedelta(days=index),
            timeframe="1d", open=value, high=value * Decimal("1.01"),
            low=value * Decimal("0.99"), close=value, volume=Decimal("10000"),
            volume_unit="synthetic_units", currency="USD",
            volume_type=VolumeType.TRADED, source="synthetic_test_only",
            adjustment="unadjusted_synthetic",
        ))
    return bars


@pytest.mark.skipif(find_spec("lightgbm") is None, reason="install the optional research extra")
def test_lightgbm_experiment_runs_with_held_out_test_set():
    result = run_lightgbm_experiment(
        make_bars(),
        LightGBMExperimentConfig(
            lookback=20, horizon=1, num_boost_round=30,
            early_stopping_rounds=5, min_data_in_leaf=5, seed=9,
        ),
    )
    assert result["research_only"] is True
    assert result["execution"] == "none; predictions are not connected to portfolio or order systems"
    split = result["split"]
    assert split["train_last_label_end"] < split["validation_first_timestamp"]
    assert split["validation_last_label_end"] < split["test_first_timestamp"]
    metrics = result["test_metrics"]["lightgbm"]
    assert all(math.isfinite(value) for value in metrics.values())
    assert 0 <= metrics["accuracy_at_0_5"] <= 1
    assert result["model"]["library"] == "LightGBM"
