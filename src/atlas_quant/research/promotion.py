"""Evidence gate for promoting a research strategy to forward paper observation.

Eligibility here means permission to observe in a paper environment only.
It never authorizes live trading or demonstrates future profitability.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ResearchPromotionPolicy:
    minimum_walk_forward_folds: int = 3
    minimum_out_of_sample_samples: int = 60
    require_locked_final_holdout: bool = True
    require_verified_manifest: bool = True
    require_data_rights_review: bool = True
    require_corporate_action_review: bool = True
    require_instrument_dataset_readiness: bool = True
    require_fee_slippage_stress_test: bool = True
    require_disjoint_test_windows: bool = True
    require_benchmark_comparison: bool = True
    require_reproducible_run: bool = True

    def __post_init__(self) -> None:
        if (
            not isinstance(self.minimum_walk_forward_folds, int)
            or isinstance(self.minimum_walk_forward_folds, bool)
            or self.minimum_walk_forward_folds < 1
        ):
            raise ValueError("minimum_walk_forward_folds must be a positive integer")
        if (
            not isinstance(self.minimum_out_of_sample_samples, int)
            or isinstance(self.minimum_out_of_sample_samples, bool)
            or self.minimum_out_of_sample_samples < 1
        ):
            raise ValueError("minimum_out_of_sample_samples must be a positive integer")
        for field_name in (
            "require_locked_final_holdout",
            "require_verified_manifest",
            "require_data_rights_review",
            "require_corporate_action_review",
            "require_instrument_dataset_readiness",
            "require_fee_slippage_stress_test",
            "require_disjoint_test_windows",
            "require_benchmark_comparison",
            "require_reproducible_run",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise TypeError(f"{field_name} must be a boolean")


@dataclass(frozen=True, slots=True)
class ResearchPromotionEvidence:
    walk_forward_fold_count: int
    out_of_sample_samples: int
    final_holdout_locked: bool
    dataset_manifest_verified: bool
    data_rights_reviewed: bool
    corporate_action_reviewed: bool
    instrument_dataset_readiness_passed: bool
    fee_slippage_stress_tested: bool
    disjoint_test_windows: bool
    benchmark_comparison_completed: bool
    research_run_reproducible: bool

    def __post_init__(self) -> None:
        for field_name in ("walk_forward_fold_count", "out_of_sample_samples"):
            value = getattr(self, field_name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise TypeError(f"{field_name} must be an integer")
            if value < 0:
                raise ValueError("research sample counts cannot be negative")
        for field_name in (
            "final_holdout_locked",
            "dataset_manifest_verified",
            "data_rights_reviewed",
            "corporate_action_reviewed",
            "instrument_dataset_readiness_passed",
            "fee_slippage_stress_tested",
            "disjoint_test_windows",
            "benchmark_comparison_completed",
            "research_run_reproducible",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise TypeError(f"{field_name} must be a boolean")


@dataclass(frozen=True, slots=True)
class ResearchPromotionDecision:
    eligible_for_forward_paper: bool
    blocking_reasons: tuple[str, ...]
    scope: str = "forward paper observation only"
    live_execution_eligible: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.eligible_for_forward_paper, bool):
            raise TypeError("eligible_for_forward_paper must be a boolean")
        if not isinstance(self.blocking_reasons, tuple):
            raise TypeError("blocking_reasons must be an immutable tuple")
        if self.eligible_for_forward_paper and self.blocking_reasons:
            raise ValueError("eligible promotion cannot contain blocking reasons")
        if not self.eligible_for_forward_paper and not self.blocking_reasons:
            raise ValueError("blocked promotion requires at least one reason")
        if self.live_execution_eligible:
            raise ValueError("research promotion can never authorize live execution")
        if self.scope != "forward paper observation only":
            raise ValueError("research promotion scope cannot be expanded")


def evaluate_research_promotion(
    evidence: ResearchPromotionEvidence,
    policy: ResearchPromotionPolicy | None = None,
) -> ResearchPromotionDecision:
    """Check evidence completeness before a strategy enters forward paper observation."""
    if not isinstance(evidence, ResearchPromotionEvidence):
        raise TypeError("evidence must be a ResearchPromotionEvidence")
    active_policy = policy if policy is not None else ResearchPromotionPolicy()
    blockers: list[str] = []

    if evidence.walk_forward_fold_count < active_policy.minimum_walk_forward_folds:
        blockers.append("insufficient_walk_forward_folds")
    if evidence.out_of_sample_samples < active_policy.minimum_out_of_sample_samples:
        blockers.append("insufficient_out_of_sample_samples")
    for required, field_name, code in (
        (
            active_policy.require_locked_final_holdout,
            evidence.final_holdout_locked,
            "final_holdout_not_locked",
        ),
        (
            active_policy.require_verified_manifest,
            evidence.dataset_manifest_verified,
            "dataset_manifest_not_verified",
        ),
        (
            active_policy.require_data_rights_review,
            evidence.data_rights_reviewed,
            "data_rights_not_reviewed",
        ),
        (
            active_policy.require_corporate_action_review,
            evidence.corporate_action_reviewed,
            "corporate_action_coverage_not_reviewed",
        ),
        (
            active_policy.require_instrument_dataset_readiness,
            evidence.instrument_dataset_readiness_passed,
            "instrument_dataset_readiness_not_passed",
        ),
        (
            active_policy.require_fee_slippage_stress_test,
            evidence.fee_slippage_stress_tested,
            "fee_slippage_stress_test_missing",
        ),
        (
            active_policy.require_disjoint_test_windows,
            evidence.disjoint_test_windows,
            "walk_forward_windows_not_disjoint",
        ),
        (
            active_policy.require_benchmark_comparison,
            evidence.benchmark_comparison_completed,
            "benchmark_comparison_missing",
        ),
        (
            active_policy.require_reproducible_run,
            evidence.research_run_reproducible,
            "research_run_not_reproducible",
        ),
    ):
        if required and not field_name:
            blockers.append(code)

    return ResearchPromotionDecision(
        eligible_for_forward_paper=not blockers,
        blocking_reasons=tuple(blockers),
    )
