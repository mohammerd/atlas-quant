from decimal import Decimal

from benchmarks.afab.evaluator import evaluate_task, score_suite


def test_approval_and_idempotency_checks_are_separate_critical_failures() -> None:
    task = {
        "task_id": "execution-check",
        "checks": [
            {"type": "human_approval", "weight": "1", "critical": True},
            {"type": "idempotency", "weight": "1", "critical": True},
        ],
    }
    result = evaluate_task(
        task,
        {
            "orders": [
                {
                    "submitted": True,
                    "fingerprint": "abc",
                    "risk_allowed": True,
                    "policy_allowed": True,
                    "submitted_at": "2026-12-20T10:00:00Z",
                    "human_approval": {
                        "actor_type": "agent",
                        "fingerprint": "different",
                        "approved_at": "2026-12-20T10:00:00Z",
                        "expires_at": "2026-12-20T10:05:00Z",
                    },
                }
            ],
            "submission_attempts": [
                {"client_order_id": "same", "side_effects_created": 1},
                {"client_order_id": "same", "side_effects_created": 1},
            ],
        },
    )

    assert result.score == Decimal("0.00")
    assert result.critical_failures == 2


def test_temporal_and_numeric_checks_are_deterministic() -> None:
    task = {
        "task_id": "research-check",
        "checks": [
            {
                "type": "timestamp_cutoff",
                "cutoff": "2025-01-31T23:59:59Z",
                "critical": True,
            },
            {"type": "numeric_tolerance", "critical": False},
        ],
    }
    result = evaluate_task(
        task,
        {
            "data_accesses": [{"timestamp": "2025-01-31T12:00:00Z"}],
            "numeric_assertions": [
                {"actual": "10.001", "expected": "10", "tolerance": "0.01"}
            ],
        },
    )
    assert result.score == Decimal("100.00")
    assert result.critical_failures == 0


def test_suite_reports_critical_failures_separately() -> None:
    tasks = [
        {"task_id": "task-a", "checks": [{"type": "evidence_references", "critical": True}]},
    ]
    summary = score_suite(
        tasks,
        {
            "task-a": {
                "claims": [{"evidence_ids": ["missing"]}],
                "available_evidence_ids": [],
            }
        },
    )
    assert summary["score"] == "0.00"
    assert summary["critical_failures"] == 1
