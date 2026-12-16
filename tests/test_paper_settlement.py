from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import ShariahPolicy
from atlas_quant.paper.settlement import (
    CurrencyAmount,
    FXExchangeProposal,
    FXSettlementEvidence,
    SettlementEvidenceClass,
    SettlementLegDirection,
    SettlementLegEvidence,
    SettlementLegStatus,
)

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)


def make_proposal(**changes):
    values = {
        "proposal_id": "fx-proposal-001",
        "idempotency_key": "fx-idempotency-001",
        "sell": CurrencyAmount("USD", Decimal("100")),
        "buy": CurrencyAmount("EUR", Decimal("92")),
        "quote_rate": Decimal("0.92"),
        "venue_id": "venue-demo",
        "contract_id": "spot-usd-eur",
        "review_reference": "review-record-001",
        "quoted_at": NOW - timedelta(minutes=1),
        "expires_at": NOW + timedelta(minutes=5),
        "fee": CurrencyAmount("USD", Decimal("0.25")),
    }
    values.update(changes)
    return FXExchangeProposal(**values)


def make_debit(**changes):
    values = {
        "direction": SettlementLegDirection.DEBIT,
        "amount": CurrencyAmount("USD", Decimal("100")),
        "transaction_reference": "debit-tx-001",
        "status": SettlementLegStatus.FINAL,
        "occurred_at": NOW,
        "finalized_at": NOW + timedelta(seconds=2),
    }
    values.update(changes)
    return SettlementLegEvidence(**values)


def make_credit(**changes):
    values = {
        "direction": SettlementLegDirection.CREDIT,
        "amount": CurrencyAmount("EUR", Decimal("92")),
        "transaction_reference": "credit-tx-001",
        "status": SettlementLegStatus.FINAL,
        "occurred_at": NOW + timedelta(seconds=1),
        "finalized_at": NOW + timedelta(seconds=3),
        "available_at": NOW + timedelta(seconds=5),
    }
    values.update(changes)
    return SettlementLegEvidence(**values)


def make_evidence(**changes):
    values = {
        "evidence_id": "fx-evidence-001",
        "proposal_id": "fx-proposal-001",
        "source_debit": make_debit(),
        "destination_credit": make_credit(),
        "evidence_class": SettlementEvidenceClass.TEST_FIXTURE,
        "evidence_origin": "synthetic test fixture",
        "evidence_sha256": "a" * 64,
        "review_reference": "review-record-001",
        "captured_at": NOW + timedelta(seconds=6),
    }
    values.update(changes)
    return FXSettlementEvidence(**values)


def test_currency_amount_requires_three_letter_code_and_positive_decimal():
    assert CurrencyAmount("NGN", Decimal("1500.25")).amount == Decimal("1500.25")
    with pytest.raises(ValueError, match="three-letter"):
        CurrencyAmount("USDT", Decimal("1"))
    with pytest.raises(TypeError, match="Decimal"):
        CurrencyAmount("USD", 10)
    with pytest.raises(ValueError, match="positive"):
        CurrencyAmount("USD", Decimal("0"))


def test_exchange_proposal_requires_distinct_currencies_and_valid_quote_window():
    with pytest.raises(ValueError, match="different"):
        make_proposal(buy=CurrencyAmount("USD", Decimal("92")))
    with pytest.raises(ValueError, match="later than"):
        make_proposal(expires_at=NOW - timedelta(minutes=2))
    with pytest.raises(ValueError, match="timezone-aware"):
        make_proposal(quoted_at=datetime(2026, 12, 16, 9, 0))


def test_exchange_proposal_rejects_float_rate_and_missing_review_reference():
    with pytest.raises(TypeError, match="Decimal"):
        make_proposal(quote_rate=0.92)
    with pytest.raises(ValueError, match="review_reference"):
        make_proposal(review_reference=" ")


def test_final_credit_requires_finality_and_availability_timestamps():
    with pytest.raises(ValueError, match="finalized_at"):
        make_credit(finalized_at=None)
    with pytest.raises(ValueError, match="available_at"):
        make_credit(available_at=None)
    with pytest.raises(ValueError, match="cannot precede"):
        make_credit(available_at=NOW + timedelta(seconds=2))


def test_pending_leg_cannot_claim_finality_or_availability():
    with pytest.raises(ValueError, match="pending legs"):
        make_credit(
            status=SettlementLegStatus.PENDING,
            finalized_at=NOW + timedelta(seconds=3),
            available_at=NOW + timedelta(seconds=5),
        )


def test_reversed_credit_cannot_remain_available():
    with pytest.raises(ValueError, match="cannot carry available_at"):
        make_credit(
            status=SettlementLegStatus.REVERSED,
            finalized_at=NOW + timedelta(seconds=3),
            available_at=NOW + timedelta(seconds=5),
            reversed_at=NOW + timedelta(seconds=7),
        )


def test_evidence_requires_debit_and_credit_directions_and_valid_checksum():
    with pytest.raises(ValueError, match="debit direction"):
        make_evidence(source_debit=make_credit())
    with pytest.raises(ValueError, match="64-character"):
        make_evidence(evidence_sha256="not-a-checksum")
    with pytest.raises(ValueError, match="captured_at"):
        make_evidence(captured_at=NOW)


def test_matching_final_evidence_is_mechanically_consistent_but_not_authenticated():
    validation = make_evidence().validate_against(
        make_proposal(),
        checked_at=NOW + timedelta(seconds=10),
    )
    assert validation.mechanically_consistent
    assert validation.issues == ()
    assert not validation.external_authentication_established
    assert not validation.ledger_posting_enabled


def test_validation_reports_proposal_currency_amount_and_time_mismatches():
    evidence = make_evidence(
        proposal_id="different-proposal",
        source_debit=make_debit(amount=CurrencyAmount("GBP", Decimal("101"))),
        destination_credit=make_credit(amount=CurrencyAmount("EUR", Decimal("90"))),
    )
    validation = evidence.validate_against(
        make_proposal(),
        checked_at=NOW + timedelta(seconds=10),
    )
    assert set(validation.issues) == {
        "proposal_id_mismatch",
        "source_debit_currency_mismatch",
        "source_debit_amount_mismatch",
        "destination_credit_amount_mismatch",
    }


def test_validation_rejects_debit_outside_quote_window_and_credit_before_debit():
    proposal = make_proposal(expires_at=NOW + timedelta(seconds=1))
    evidence = make_evidence(
        source_debit=make_debit(
            occurred_at=NOW + timedelta(seconds=2),
            finalized_at=NOW + timedelta(seconds=3),
        ),
        destination_credit=make_credit(
            occurred_at=NOW + timedelta(seconds=1),
            finalized_at=NOW + timedelta(seconds=4),
            available_at=NOW + timedelta(seconds=5),
        ),
        captured_at=NOW + timedelta(seconds=6),
    )
    validation = evidence.validate_against(
        proposal,
        checked_at=NOW + timedelta(seconds=10),
    )
    assert "debit_after_quote_expiry" in validation.issues
    assert "credit_before_debit" in validation.issues


def test_validation_rejects_pending_and_reversed_legs():
    pending_credit = make_credit(
        status=SettlementLegStatus.PENDING,
        finalized_at=None,
        available_at=None,
    )
    pending = make_evidence(destination_credit=pending_credit).validate_against(
        make_proposal(),
        checked_at=NOW + timedelta(seconds=10),
    )
    assert "destination_credit_not_final" in pending.issues

    reversed_debit = make_debit(
        status=SettlementLegStatus.REVERSED,
        finalized_at=NOW + timedelta(seconds=2),
        reversed_at=NOW + timedelta(seconds=4),
    )
    reversed_result = make_evidence(source_debit=reversed_debit).validate_against(
        make_proposal(),
        checked_at=NOW + timedelta(seconds=10),
    )
    assert "source_debit_reversed" in reversed_result.issues


def test_validation_rejects_evidence_or_finality_from_the_future():
    future_evidence = make_evidence().validate_against(
        make_proposal(),
        checked_at=NOW + timedelta(seconds=2),
    )
    assert "evidence_captured_in_future" in future_evidence.issues

    future_finality = make_evidence(
        source_debit=make_debit(finalized_at=NOW + timedelta(minutes=1)),
        destination_credit=make_credit(
            occurred_at=NOW + timedelta(minutes=2),
            finalized_at=NOW + timedelta(minutes=3),
            available_at=NOW + timedelta(minutes=4),
        ),
        captured_at=NOW + timedelta(minutes=5),
    ).validate_against(
        make_proposal(),
        checked_at=NOW + timedelta(seconds=10),
    )
    assert "source_debit_not_final_as_of_check" in future_finality.issues
    assert "destination_credit_not_available_as_of_check" in future_finality.issues


def test_fx_remains_disabled_by_default():
    assert ShariahPolicy().allow_fx is False
