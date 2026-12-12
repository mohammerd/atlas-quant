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


def split_chronologically(
    samples: Sequence[SupervisedSample],
    *,
    train_ratio: float = 0.60,
    validation_ratio: float = 0.20,
) -> ChronologicalSplit:
    """Split in time order and purge labels that reach the next split.

    Ratios define pre-purge sample boundaries. Samples are never shuffled.
    A training label must end before validation starts; a validation label
    must end before the untouched test period begins.
    """
    if not 0.50 <= train_ratio < 0.90:
        raise ValueError("train_ratio must be between 0.50 and 0.90")
    if not 0.05 <= validation_ratio < 0.40:
        raise ValueError("validation_ratio must be between 0.05 and 0.40")
    if train_ratio + validation_ratio >= 0.95:
        raise ValueError("train_ratio plus validation_ratio must be below 0.95")
    if len(samples) < 30:
        raise ValueError("at least 30 labelled samples are required")

    ordered = list(samples)
    if any(
        ordered[index].timestamp >= ordered[index + 1].timestamp
        for index in range(len(ordered) - 1)
    ):
        raise ValueError("samples must be strictly chronological")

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
