import pytest

from atlas_quant.research.promotion import (
    ResearchPromotionEvidence,
    ResearchPromotionPolicy,
    evaluate_research_promotion,
)


def complete_evidence(**changes):
    values = {
        "walk_forward_fold_count": 3,
        "out_of_sample_samples": 120,
        "final_holdout_locked": True,
        "dataset_manifest_verified": True,
        "data_rights_reviewed": True,
        "corporate_action_reviewed": True,
        "instrument_dataset_readiness_passed": True,
        "fee_slippage_stress_tested": True,
        "disjoint_test_windows": True,
        "benchmark_comparison_completed": True,
        "research_run_reproducible": True,
    }
    values.update(changes)
    return ResearchPromotionEvidence(**values)


def test_complete_evidence_is_eligible_for_forward_paper_observation_only():
    decision = evaluate_research_promotion(complete_evidence())
    assert decision.eligible_for_forward_paper is True
    assert decision.blocking_reasons == ()
    assert decision.scope == "forward paper observation only"
    assert decision.live_execution_eligible is False


def test_missing_research_evidence_blocks_paper_promotion():
    evidence = complete_evidence(
        walk_forward_fold_count=1,
        out_of_sample_samples=20,
        final_holdout_locked=False,
        dataset_manifest_verified=False,
        data_rights_reviewed=False,
        corporate_action_reviewed=False,
        instrument_dataset_readiness_passed=False,
        fee_slippage_stress_tested=False,
        disjoint_test_windows=False,
        benchmark_comparison_completed=False,
        research_run_reproducible=False,
    )
    decision = evaluate_research_promotion(evidence)
    assert decision.eligible_for_forward_paper is False
    assert "insufficient_walk_forward_folds" in decision.blocking_reasons
    assert "final_holdout_not_locked" in decision.blocking_reasons
    assert "dataset_manifest_not_verified" in decision.blocking_reasons
    assert "instrument_dataset_readiness_not_passed" in decision.blocking_reasons
    assert "fee_slippage_stress_test_missing" in decision.blocking_reasons


def test_promotion_thresholds_are_configurable():
    evidence = complete_evidence(walk_forward_fold_count=2, out_of_sample_samples=80)
    policy = ResearchPromotionPolicy(
        minimum_walk_forward_folds=2,
        minimum_out_of_sample_samples=80,
    )
    assert evaluate_research_promotion(evidence, policy).eligible_for_forward_paper


def test_promotion_never_allows_live_execution():
    with pytest.raises(ValueError, match="never authorize live execution"):
        from atlas_quant.research.promotion import ResearchPromotionDecision

        ResearchPromotionDecision(
            eligible_for_forward_paper=True,
            blocking_reasons=(),
            live_execution_eligible=True,
        )


def test_invalid_promotion_counts_are_rejected():
    with pytest.raises(ValueError, match="cannot be negative"):
        complete_evidence(walk_forward_fold_count=-1)
    with pytest.raises(TypeError, match="must be a boolean"):
        complete_evidence(final_holdout_locked="yes")
