"""Optional LightGBM next-period direction experiment (research metrics only)."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite, log
from statistics import mean

import numpy as np

from atlas_quant.models import MarketBar
from atlas_quant.research.features import FEATURE_NAMES, build_supervised_samples
from atlas_quant.research.splits import split_chronologically


@dataclass(frozen=True, slots=True)
class LightGBMExperimentConfig:
    lookback: int = 20
    horizon: int = 1
    train_ratio: float = 0.60
    validation_ratio: float = 0.20
    num_boost_round: int = 200
    early_stopping_rounds: int = 20
    learning_rate: float = 0.03
    num_leaves: int = 7
    min_data_in_leaf: int = 10
    seed: int = 17

    def __post_init__(self) -> None:
        if self.num_boost_round < 1:
            raise ValueError("num_boost_round must be positive")
        if self.early_stopping_rounds < 1:
            raise ValueError("early_stopping_rounds must be positive")
        if not 0 < self.learning_rate <= 1:
            raise ValueError("learning_rate must be in (0, 1]")
        if self.num_leaves < 2 or self.min_data_in_leaf < 1:
            raise ValueError("num_leaves must be >= 2 and min_data_in_leaf must be positive")


def _log_loss(labels: list[int], probabilities: list[float]) -> float:
    epsilon = 1e-15
    terms = []
    for label, probability in zip(labels, probabilities, strict=True):
        p = min(max(probability, epsilon), 1.0 - epsilon)
        terms.append(-(label * log(p) + (1 - label) * log(1 - p)))
    return mean(terms)


def _binary_metrics(labels: list[int], probabilities: list[float]) -> dict[str, float]:
    predictions = [1 if probability >= 0.5 else 0 for probability in probabilities]
    return {
        "accuracy_at_0_5": mean([
            float(prediction == label)
            for prediction, label in zip(predictions, labels, strict=True)
        ]),
        "log_loss": _log_loss(labels, probabilities),
        "brier_score": mean([
            (probability - label) ** 2
            for probability, label in zip(probabilities, labels, strict=True)
        ]),
        "positive_rate": mean([float(label) for label in labels]),
        "predicted_up_rate": mean([float(prediction) for prediction in predictions]),
    }


def run_lightgbm_experiment(
    bars: list[MarketBar],
    config: LightGBMExperimentConfig = LightGBMExperimentConfig(),
) -> dict[str, object]:
    """Train with chronological validation and report one untouched test period.

    The target is whether the next-period close is higher than the decision
    close. This experiment does not generate a trade instruction or estimate
    investable returns.
    """
    try:
        import lightgbm as lgb
    except ImportError as exc:
        raise RuntimeError(
            "LightGBM is optional. Install it with: pip install -e '.[research]'"
        ) from exc

    samples = build_supervised_samples(bars, lookback=config.lookback, horizon=config.horizon)
    split = split_chronologically(
        samples, train_ratio=config.train_ratio, validation_ratio=config.validation_ratio
    )

    train_labels = np.asarray([sample.target for sample in split.train], dtype=np.int32)
    validation_labels = np.asarray(
        [sample.target for sample in split.validation], dtype=np.int32
    )
    test_labels = [sample.target for sample in split.test]
    if len(set(train_labels.tolist())) < 2:
        raise ValueError("training period contains only one target class; collect more diverse data")

    def matrix(rows):
        return np.asarray(
            [[sample.features[name] for name in FEATURE_NAMES] for sample in rows],
            dtype=np.float64,
        )

    train_set = lgb.Dataset(
        matrix(split.train), label=train_labels, feature_name=list(FEATURE_NAMES)
    )
    validation_set = lgb.Dataset(
        matrix(split.validation), label=validation_labels,
        feature_name=list(FEATURE_NAMES), reference=train_set,
    )

    parameters = {
        "objective": "binary",
        "metric": "binary_logloss",
        "learning_rate": config.learning_rate,
        "num_leaves": config.num_leaves,
        "min_data_in_leaf": config.min_data_in_leaf,
        "lambda_l2": 1.0,
        "verbosity": -1,
        "seed": config.seed,
        "feature_fraction_seed": config.seed,
        "bagging_seed": config.seed,
        "data_random_seed": config.seed,
        "deterministic": True,
        "force_col_wise": True,
        "num_threads": 1,
    }
    model = lgb.train(
        parameters,
        train_set,
        num_boost_round=config.num_boost_round,
        valid_sets=[validation_set],
        valid_names=["validation"],
        callbacks=[
            lgb.early_stopping(config.early_stopping_rounds, verbose=False),
            lgb.log_evaluation(period=0),
        ],
    )

    predictions = [
        float(value)
        for value in model.predict(
            matrix(split.test), num_iteration=model.best_iteration or config.num_boost_round
        )
    ]
    if len(predictions) != len(test_labels) or not all(isfinite(p) for p in predictions):
        raise RuntimeError("model returned invalid test predictions")

    training_positive_rate = mean([float(label) for label in train_labels])
    baseline_probabilities = [training_positive_rate] * len(test_labels)
    baseline_predictions = [1 if training_positive_rate >= 0.5 else 0] * len(test_labels)
    feature_importance = {
        name: float(value)
        for name, value in zip(
            FEATURE_NAMES, model.feature_importance(importance_type="gain"), strict=True
        )
    }
    data_description = {
        "instrument_id": bars[0].instrument_id,
        "asset_class": bars[0].asset_class.value,
        "venue": bars[0].venue,
        "timeframe": bars[0].timeframe,
        "currency": bars[0].currency,
        "source": bars[0].source,
        "adjustment": bars[0].adjustment,
        "bars": len(bars),
        "label_horizon_bars": config.horizon,
    }
    split_description = {
        "train_samples": len(split.train),
        "validation_samples": len(split.validation),
        "test_samples": len(split.test),
        "purged_train_samples": split.purged_train,
        "purged_validation_samples": split.purged_validation,
        "validation_start_boundary": split.train_boundary,
        "test_start_boundary": split.test_boundary,
        "train_first_timestamp": split.train[0].timestamp.isoformat(),
        "train_last_label_end": split.train[-1].label_end_timestamp.isoformat(),
        "validation_first_timestamp": split.validation[0].timestamp.isoformat(),
        "validation_last_label_end": split.validation[-1].label_end_timestamp.isoformat(),
        "test_first_timestamp": split.test[0].timestamp.isoformat(),
        "test_last_label_end": split.test[-1].label_end_timestamp.isoformat(),
    }

    return {
        "research_only": True,
        "experiment": "lightgbm_next_period_direction",
        "notice": (
            "Classification research only. Probabilities are not investment advice, a trade "
            "signal, expected return, Shariah ruling or evidence of profitability."
        ),
        "data": data_description,
        "config": asdict(config),
        "split": split_description,
        "model": {
            "library": "LightGBM",
            "best_iteration": int(model.best_iteration or config.num_boost_round),
            "feature_importance_gain": feature_importance,
        },
        "test_metrics": {
            "lightgbm": _binary_metrics(test_labels, predictions),
            "majority_class_baseline": {
                "accuracy": mean([
                    float(prediction == label)
                    for prediction, label in zip(baseline_predictions, test_labels, strict=True)
                ]),
                "log_loss": _log_loss(test_labels, baseline_probabilities),
                "training_positive_rate": training_positive_rate,
            },
        },
        "execution": "none; predictions are not connected to portfolio or order systems",
    }
