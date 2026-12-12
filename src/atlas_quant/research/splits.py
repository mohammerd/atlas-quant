"""Chronological train/validation/test splits with label-boundary purging."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from atlas_quant.research.features import SupervisedSample


@dataclass(frozen=True, slots=True)
class ChronologicalSplit:
    """Chronological samples with boundary-overlapping labels removed."""

    train: tuple[SupervisedSample, ...]
    validation: tuple[SupervisedSample, ...]
    test: tuple[SupervisedSample, ...]
    purged_train: int
    purged_validation: int
    train_boundary: str
    test_boundary: str


@dataclass(frozen=True, slots=True)
class WalkForwardSplit:
    """One expanding-window fold with disjoint out-of-sample test periods."""

    fold_number: int
    train: tuple[SupervisedSample, ...]
    validation: tuple[SupervisedSample, ...]
    test: tuple[SupervisedSample, ...]
    purged_train: int
    purged_validation: int
    purged_test: int
    validation_boundary: str
    test_boundary: str


def _validate_sample_order(samples: Sequence[SupervisedSample]) -> list[SupervisedSample]:
    ordered = list(samples)
    if any(
        ordered[index].timestamp >= ordered[index + 1].timestamp
        for index in range(len(ordered) - 1)
    ):
        raise ValueError("samples must be strictly chronological")
    if any(sample.label_end_timestamp <= sample.timestamp for sample in ordered):
        raise ValueError("each label_end_timestamp must follow its decision timestamp")
    return ordered


def split_chronologically(
    samples: Sequence[SupervisedSample],
    *,
    train_ratio: float = 0.60,
    validation_ratio: float = 0.20,
) -> ChronologicalSplit:
    """Split in time order and purge labels that reach the next split."""
    if not 0.50 <= train_ratio < 0.90:
        raise ValueError("train_ratio must be between 0.50 and 0.90")
    if not 0.05 <= validation_ratio < 0.40:
        raise ValueError("validation_ratio must be between 0.05 and 0.40")
    if train_ratio + validation_ratio >= 0.95:
        raise ValueError("train_ratio plus validation_ratio must be below 0.95")
    if len(samples) < 30:
        raise ValueError("at least 30 labelled samples are required")

    ordered = _validate_sample_order(samples)
    train_end = int(len(ordered) * train_ratio)
    validation_end = int(len(ordered) * (train_ratio + validation_ratio))
    if train_end < 10 or validation_end - train_end < 5 or len(ordered) - validation_end < 5:
        raise ValueError("split leaves too few samples in a partition")

    validation_start = ordered[train_end].timestamp
    test_start = ordered[validation_end].timestamp
    train_candidates = ordered[:train_end]
    validation_candidates = ordered[train_end:validation_end]
    test_candidates = ordered[validation_end:]
    train = tuple(s for s in train_candidates if s.label_end_timestamp < validation_start)
    validation = tuple(s for s in validation_candidates if s.label_end_timestamp < test_start)
    test = tuple(test_candidates)

    if len(train) < 10 or len(validation) < 5 or len(test) < 5:
        raise ValueError("purging left too few samples; use more historical data")
    if train[-1].label_end_timestamp >= validation[0].timestamp:
        raise AssertionError("training label leakage across validation boundary")
    if validation[-1].label_end_timestamp >= test[0].timestamp:
        raise AssertionError("validation label leakage across test boundary")

    return ChronologicalSplit(
        train=train,
        validation=validation,
        test=test,
        purged_train=len(train_candidates) - len(train),
        purged_validation=len(validation_candidates) - len(validation),
        train_boundary=validation_start.isoformat(),
        test_boundary=test_start.isoformat(),
    )


def split_walk_forward(
    samples: Sequence[SupervisedSample],
    *,
    initial_train_ratio: float = 0.50,
    validation_ratio: float = 0.15,
    test_ratio: float = 0.10,
) -> tuple[WalkForwardSplit, ...]:
    """Build expanding training folds and consecutive, disjoint test windows.

    Validation and test window sizes remain fixed. Each subsequent fold
    advances by one test-window length, so test decisions are not reused.
    Test labels reaching the next test window are purged as well, preventing
    multi-bar forward labels from overlapping adjacent test folds.
    """
    if not 0.40 <= initial_train_ratio <= 0.80:
        raise ValueError("initial_train_ratio must be between 0.40 and 0.80")
    if not 0.05 <= validation_ratio <= 0.25:
        raise ValueError("validation_ratio must be between 0.05 and 0.25")
    if not 0.05 <= test_ratio <= 0.25:
        raise ValueError("test_ratio must be between 0.05 and 0.25")
    if initial_train_ratio + validation_ratio + test_ratio >= 1.0 - 1e-12:
        raise ValueError("initial train, validation and test ratios must sum to less than 1")
    if len(samples) < 60:
        raise ValueError("at least 60 labelled samples are required for walk-forward evaluation")

    ordered = _validate_sample_order(samples)
    train_end = int(len(ordered) * initial_train_ratio)
    validation_size = int(len(ordered) * validation_ratio)
    test_size = int(len(ordered) * test_ratio)
    if train_end < 20 or validation_size < 5 or test_size < 5:
        raise ValueError("walk-forward ratios leave too few samples in a window")

    folds: list[WalkForwardSplit] = []
    while train_end + validation_size + test_size <= len(ordered):
        validation_end = train_end + validation_size
        test_end = validation_end + test_size
        validation_start = ordered[train_end].timestamp
        test_start = ordered[validation_end].timestamp

        train_candidates = ordered[:train_end]
        validation_candidates = ordered[train_end:validation_end]
        test_candidates = ordered[validation_end:test_end]
        train = tuple(
            sample for sample in train_candidates
            if sample.label_end_timestamp < validation_start
        )
        validation = tuple(
            sample for sample in validation_candidates
            if sample.label_end_timestamp < test_start
        )
        if test_end < len(ordered):
            next_test_start = ordered[test_end].timestamp
            test = tuple(
                sample for sample in test_candidates
                if sample.label_end_timestamp < next_test_start
            )
        else:
            test = tuple(test_candidates)

        if len(train) < 20 or len(validation) < 5 or len(test) < 5:
            raise ValueError(
                "purging left too few samples in a walk-forward fold; use more history"
            )
        if train[-1].label_end_timestamp >= validation[0].timestamp:
            raise AssertionError("training label leakage across walk-forward validation boundary")
        if validation[-1].label_end_timestamp >= test[0].timestamp:
            raise AssertionError("validation label leakage across walk-forward test boundary")

        folds.append(WalkForwardSplit(
            fold_number=len(folds) + 1,
            train=train,
            validation=validation,
            test=test,
            purged_train=len(train_candidates) - len(train),
            purged_validation=len(validation_candidates) - len(validation),
            purged_test=len(test_candidates) - len(test),
            validation_boundary=validation_start.isoformat(),
            test_boundary=test_start.isoformat(),
        ))
        train_end += test_size

    if len(folds) < 2:
        raise ValueError(
            "walk-forward evaluation requires at least two test windows; "
            "provide more historical data or reduce the window ratios"
        )

    for previous, current in zip(folds, folds[1:], strict=False):
        if previous.test[-1].label_end_timestamp >= current.test[0].timestamp:
            raise AssertionError("walk-forward test labels overlap or are out of order")

    return tuple(folds)
