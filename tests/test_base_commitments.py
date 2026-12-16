import copy

import pytest

from atlas_quant.base.commitments import (
    HASH_ALGORITHM,
    SCHEMA_VERSION,
    build_research_commitment,
    verify_research_commitment,
)


def test_commitment_is_deterministic_for_same_payload_and_salt():
    payload = {"run_id": "run-001", "metrics": {"return": "0.12", "drawdown": "0.04"}}
    salt = bytes.fromhex("a1" * 32)

    first = build_research_commitment(payload, salt=salt)
    second = build_research_commitment({"metrics": payload["metrics"], "run_id": "run-001"}, salt=salt)

    assert first == second
    assert first["schema_version"] == SCHEMA_VERSION
    assert first["hash_algorithm"] == HASH_ALGORITHM
    assert first["commitment"].startswith("0x")
    assert verify_research_commitment(first)


def test_commitment_uses_a_fresh_random_salt_by_default():
    payload = {"run_id": "run-002"}
    first = build_research_commitment(payload)
    second = build_research_commitment(payload)

    assert first["salt_hex"] != second["salt_hex"]
    assert first["commitment"] != second["commitment"]
    assert verify_research_commitment(first)
    assert verify_research_commitment(second)


def test_payload_or_salt_tampering_breaks_verification():
    original = build_research_commitment({"run_id": "run-003", "result": {"score": 5}})
    altered_payload = copy.deepcopy(original)
    altered_payload["payload"]["result"]["score"] = 6
    altered_salt = copy.deepcopy(original)
    altered_salt["salt_hex"] = "00" * 32

    assert not verify_research_commitment(altered_payload)
    assert not verify_research_commitment(altered_salt)


@pytest.mark.parametrize("salt", [b"", b"x" * 31, b"x" * 33, "a1" * 32])
def test_build_rejects_non_32_byte_salt(salt):
    with pytest.raises(ValueError, match="salt"):
        build_research_commitment({"run_id": "run-004"}, salt=salt)


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"number": float("nan")},
        {"nested": {"number": float("inf")}},
        {"invalid": object()},
        {1: "non-string key"},
    ],
)
def test_build_rejects_non_json_payloads(payload):
    with pytest.raises(ValueError):
        build_research_commitment(payload)


def test_verify_rejects_unknown_or_missing_bundle_fields():
    bundle = build_research_commitment({"run_id": "run-005"})
    malformed = {**bundle, "unexpected": "field"}

    with pytest.raises(ValueError, match="fields"):
        verify_research_commitment(malformed)


def test_verify_returns_false_for_digest_mismatch():
    bundle = build_research_commitment({"run_id": "run-006"})
    bundle["commitment"] = "0x" + ("00" * 32)

    assert not verify_research_commitment(bundle)
