"""Expanding-window LightGBM evaluation with purged walk-forward splits."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite, log
from statistics import mean, pstdev

from atlas_quant.models import MarketBar
from atlas_quant.research.features import FEATURE_NAMES, build_supervised_samples
from atlas_quant.research.splits import split_walk_forward


@dataclass(frozen=True, slots=True)
class WalkForwardLightGBMConfig:
    """Configuration for repeated chronological model evaluation."""

    lookback: int = 20
    horizon: int = 1
    initial_train_ratio: float = 0.50
    validation_ratio: float = 0.15
    test_ratio: float = 0.10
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
        clipped = min(max(probability, epsilon), 1.0 - epsilon)
        terms.append(-(label * log(clipped) + (1 - label) * log(1 - clipped)))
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


def _metric_summary(
    fold_metrics: list[dict[str, float]],
) -> dict[str, dict[str, float]]:
    keys = ("accuracy_at_0_5", "log_loss", "brier_score", "positive_rate", "predicted_up_rate")
    return {
        key: {
            "mean": mean([metrics[key] for metrics in fold_metrics]),
            "population_std": pstdev([metrics[key] for metrics in fold_metrics]),
        }
        for key in keys
    }


def run_walk_forward_lightgbm_experiment(
    bars: list[MarketBar],
    config: WalkForwardLightGBMConfig = WalkForwardLightGBMConfig(),
) -> dict[str, object]:
    """Evaluate LightGBM across consecutive out-of-sample windows.

    Each fold selects its boosting iteration using only its own validation
    window. Test predictions are pooled and compared with a fold-specific
    training-rate baseline. No predictions enter a portfolio or execution
    system.
    """
    try:
        import lightgbm as lgb
        import numpy as np
    except ImportError as exc:
        raise RuntimeError(
            "LightGBM is optional. Install it with: pip install -e '.[research]'"
        ) from exc

    samples = build_supervised_samples(bars, lookback=config.lookback, horizon=config.horizon)
    folds = split_walk_forward(
        samples,
        initial_train_ratio=config.initial_train_ratio,
        validation_ratio=config.validation_ratio,
        test_ratio=config.test_ratio,
    )

    def matrix(rows):
        return np.asarray(
            [[sample.features[name] for name in FEATURE_NAMES] for sample in rows],
            dtype=np.float64,
        )

    pooled_labels: list[int] = []
    pooled_predictions: list[float] = []
    pooled_baseline_probabilities: list[float] = []
    fold_model_metrics: list[dict[str, float]] = []
    fold_baseline_metrics: list[dict[str, float]] = []
    fold_reports: list[dict[str, object]] = []
    importance_shares = {name: 0.0 for name in FEATURE_NAMES}

    for fold in folds:
        train_labels = np.asarray([sample.target for sample in fold.train], dtype=np.int32)
        validation_labels = np.asarray(
            [sample.target for sample in fold.validation], dtype=np.int32
        )
        test_labels = [sample.target for sample in fold.test]
        if len(set(train_labels.tolist())) < 2:
            raise ValueError(
                f"fold {fold.fold_number} training window contains only one target class"
            )

        train_set = lgb.Dataset(
            matrix(fold.train), label=train_labels, feature_name=list(FEATURE_NAMES)
        )
        validation_set = lgb.Dataset(
            matrix(fold.validation),
            label=validation_labels,
            feature_name=list(FEATURE_NAMES),
            reference=train_set,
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
        model_probabilities = [
            float(value)
            for value in model.predict(
                matrix(fold.test),
                num_iteration=model.best_iteration or config.num_boost_round,
            )
        ]
        if len(model_probabilities) != len(test_labels) or not all(
            isfinite(value) and 0.0 <= value <= 1.0 for value in model_probabilities
        ):
            raise RuntimeError(f"fold {fold.fold_number} produced invalid test probabilities")

        training_positive_rate = mean([float(label) for label in train_labels])
        baseline_probabilities = [training_positive_rate] * len(test_labels)
        model_metrics = _binary_metrics(test_labels, model_probabilities)
        baseline_metrics = _binary_metrics(test_labels, baseline_probabilities)
        fold_model_metrics.append(model_metrics)
        fold_baseline_metrics.append(baseline_metrics)
        pooled_labels.extend(test_labels)
        pooled_predictions.extend(model_probabilities)
        pooled_baseline_probabilities.extend(baseline_probabilities)

        gain_values = [
            float(value) for value in model.feature_importance(importance_type="gain")
        ]
        gain_total = sum(gain_values)
        for name, value in zip(FEATURE_NAMES, gain_values, strict=True):
            if gain_total > 0:
                importance_shares[name] += value / gain_total

        fold_reports.append({
            "fold": fold.fold_number,
            "train_samples": len(fold.train),
            "validation_samples": len(fold.validation),
            "test_samples": len(fold.test),
            "purged_train_samples": fold.purged_train,
            "purged_validation_samples": fold.purged_validation,
            "purged_test_samples": fold.purged_test,
            "validation_boundary": fold.validation_boundary,
            "test_boundary": fold.test_boundary,
            "train_first_timestamp": fold.train[0].timestamp.isoformat(),
            "train_last_label_end": fold.train[-1].label_end_timestamp.isoformat(),
            "validation_first_timestamp": fold.validation[0].timestamp.isoformat(),
            "validation_last_label_end": fold.validation[-1].label_end_timestamp.isoformat(),
            "test_first_timestamp": fold.test[0].timestamp.isoformat(),
            "test_last_label_end": fold.test[-1].label_end_timestamp.isoformat(),
            "training_positive_rate": training_positive_rate,
            "best_iteration": int(model.best_iteration or config.num_boost_round),
            "lightgbm_metrics": model_metrics,
            "training_rate_baseline_metrics": baseline_metrics,
        })

    return {
        "research_only": True,
        "experiment": "lightgbm_walk_forward_next_period_direction",
        "notice": (
            "Research-only classification. Metrics are not investment advice, trade signals, "
            "expected returns, a Shariah ruling or evidence of profitability. Repeated "
            "walk-forward results are not a substitute for a final locked holdout."
        ),
        "data": {
            "instrument_id": bars[0].instrument_id,
            "asset_class": bars[0].asset_class.value,
            "venue": bars[0].venue,
            "timeframe": bars[0].timeframe,
            "currency": bars[0].currency,
            "source": bars[0].source,
            "adjustment": bars[0].adjustment,
            "bars": len(bars),
            "label_horizon_bars": config.horizon,
        },
        "config": asdict(config),
        "evaluation": {
            "method": "expanding training window; fixed validation and test windows",
            "fold_count": len(folds),
            "out_of_sample_samples": len(pooled_labels),
            "out_of_sample_start": folds[0].test[0].timestamp.isoformat(),
            "out_of_sample_end": folds[-1].test[-1].label_end_timestamp.isoformat(),
            "test_windows_are_disjoint": True,
            "test_label_intervals_are_disjoint": True,
            "metrics_are_pooled_across_all_test_windows": True,
        },
        "model": {
            "library": "LightGBM",
            "version": str(getattr(lgb, "__version__", "unknown")),
            "mean_feature_importance_gain_share": {
                name: value / len(folds) for name, value in importance_shares.items()
            },
        },
        "out_of_sample_metrics": {
            "lightgbm": _binary_metrics(pooled_labels, pooled_predictions),
            "training_rate_baseline": _binary_metrics(
                pooled_labels, pooled_baseline_probabilities
            ),
        },
        "fold_metric_summary": {
            "lightgbm": _metric_summary(fold_model_metrics),
            "training_rate_baseline": _metric_summary(fold_baseline_metrics),
        },
        "folds": fold_reports,
        "execution": "none; predictions are not connected to portfolio or order systems",
    }
