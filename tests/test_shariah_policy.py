from dataclasses import replace
from datetime import UTC, datetime, timedelta
from atlas_quant.compliance.policy import (
    ReviewStatus, ShariahPolicy, ShariahReview, Side, TradeProposal,
    TransactionKind, evaluate_trade,
)
from atlas_quant.models import AssetClass

NOW = datetime(2026, 12, 12, tzinfo=UTC)

def review():
    return ShariahReview("ABC", ReviewStatus.APPROVED, "Test adviser", "Test method",
                         "TEST-001", NOW - timedelta(days=1), NOW + timedelta(days=30))

def proposal(**changes):
    values = dict(instrument_id="ABC", asset_class=AssetClass.EQUITY, side=Side.BUY,
                  transaction_kind=TransactionKind.SPOT, cash_funded=True)
    values.update(changes)
    return TradeProposal(**values)

def test_unreviewed_is_blocked():
    result = evaluate_trade(proposal(), None, now=NOW)
    assert not result.policy_checks_passed and result.code == "missing_shariah_review"

def test_approved_fixture_only_passes_configured_checks():
    result = evaluate_trade(proposal(), review(), now=NOW)
    assert result.policy_checks_passed and "not a fatwa" in result.explanation

def test_expired_review_is_blocked():
    old = replace(review(), expires_at=NOW - timedelta(seconds=1))
    assert evaluate_trade(proposal(), old, now=NOW).code == "expired_shariah_review"

def test_crypto_spot_is_enabled_by_default_without_mandatory_review():
    item = proposal(asset_class=AssetClass.CRYPTO)
    assert ShariahPolicy().allow_crypto is True
    decision = evaluate_trade(item, None, now=NOW)
    assert decision.policy_checks_passed
    assert "not a fatwa" in decision.explanation
    assert decision.policy_version == "0.2.0"

    strict = ShariahPolicy(require_crypto_spot_review=True)
    assert evaluate_trade(item, None, strict, now=NOW).code == "missing_shariah_review"
    assert evaluate_trade(item, review(), strict, now=NOW).policy_checks_passed
    assert evaluate_trade(
        item, None, ShariahPolicy(allow_crypto=False), now=NOW
    ).code == "asset_class_disabled"


def test_crypto_futures_remain_blocked():
    item = proposal(
        asset_class=AssetClass.CRYPTO,
        transaction_kind=TransactionKind.FUTURE,
    )
    assert evaluate_trade(item, review(), now=NOW).code == "prohibited_transaction_structure"

def test_perpetual_is_blocked():
    item = proposal(transaction_kind=TransactionKind.PERPETUAL)
    assert evaluate_trade(item, None, now=NOW).code == "prohibited_transaction_structure"

def test_fx_remains_disabled_even_when_sarf_evidence_is_supplied():
    item = TradeProposal(
        "EUR/USD",
        AssetClass.FX,
        Side.BUY,
        TransactionKind.SPOT,
        True,
        possession_confirmed=True,
        same_session_settlement=True,
        fx_sarf_review_confirmed=True,
    )
    fx_review = replace(review(), instrument_id="EUR/USD")
    assert ShariahPolicy().allow_fx is False
    assert evaluate_trade(item, fx_review, now=NOW).code == "asset_class_disabled"


def test_fx_requires_explicit_sarf_review_flag_after_separate_enablement():
    item = TradeProposal(
        "EUR/USD",
        AssetClass.FX,
        Side.BUY,
        TransactionKind.SPOT,
        True,
        possession_confirmed=True,
        same_session_settlement=True,
    )
    fx_review = replace(review(), instrument_id="EUR/USD")
    decision = evaluate_trade(
        item, fx_review, ShariahPolicy(allow_fx=True), now=NOW
    )
    assert decision.code == "fx_sarf_conditions_unverified"


def test_fx_requires_same_session_settlement_and_constructive_possession():
    fx_review = replace(review(), instrument_id="EUR/USD")
    policy = ShariahPolicy(allow_fx=True)

    no_settlement = TradeProposal(
        "EUR/USD",
        AssetClass.FX,
        Side.BUY,
        TransactionKind.SPOT,
        True,
        possession_confirmed=True,
        fx_sarf_review_confirmed=True,
    )
    no_possession = replace(
        no_settlement,
        same_session_settlement=True,
        possession_confirmed=False,
    )

    assert evaluate_trade(
        no_settlement, fx_review, policy, now=NOW
    ).code == "fx_settlement_not_verified"
    assert evaluate_trade(
        no_possession, fx_review, policy, now=NOW
    ).code == "fx_settlement_not_verified"


def test_leverage_is_blocked():
    item = proposal(leverage=True)
    assert evaluate_trade(item, review(), now=NOW).code == "financing_not_permitted"

def test_sell_requires_ownership_and_possession():
    item = proposal(side=Side.SELL)
    assert evaluate_trade(item, review(), now=NOW).code == "ownership_not_established"

def test_review_must_match_instrument():
    item = proposal(instrument_id="XYZ")
    assert evaluate_trade(item, review(), now=NOW).code == "review_scope_mismatch"

def test_fx_requires_explicit_sarf_review_and_settlement():
    item = TradeProposal("EUR/USD", AssetClass.FX, Side.BUY, TransactionKind.SPOT, True,
                         possession_confirmed=True, same_session_settlement=True,
                         fx_sarf_review_confirmed=True)
    fx_review = replace(review(), instrument_id="EUR/USD")
    assert evaluate_trade(item, fx_review, ShariahPolicy(allow_fx=True), now=NOW).policy_checks_passed
