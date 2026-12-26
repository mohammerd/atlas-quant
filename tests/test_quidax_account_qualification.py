from datetime import UTC, datetime
from decimal import Decimal

import pytest

from atlas_quant.execution.quidax_account import (
    QuidaxAccountDataError,
    QuidaxLiveExecutionNotQualified,
    QuidaxOrderExecutionCapabilities,
    parse_quidax_wallet_inventory,
)


NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)


def wallet(
    currency="usdt",
    *,
    balance="100.25",
    locked="10.25",
    staked="0.0",
    converted="100.25",
    reference="ngn",
    is_crypto=False,
):
    return {
        "id": f"wallet-{currency}",
        "currency": currency,
        "balance": balance,
        "locked": locked,
        "staked": staked,
        "converted_balance": converted,
        "reference_currency": reference,
        "is_crypto": is_crypto,
        "created_at": "2026-01-01T00:00:00.000Z",
        "updated_at": "2026-12-26T08:59:00.000Z",
        # Intentionally present in provider responses but must not be retained.
        "deposit_address": "private-deposit-address",
        "destination_tag": "private-destination-tag",
        "user": {"id": "private-user-id", "email": "private@example.invalid"},
    }


def test_wallet_inventory_preserves_raw_balances_without_spendable_inference():
    report = parse_quidax_wallet_inventory(
        {"status": "success", "data": [wallet(), wallet("btc", balance="0.25", locked="0.05", staked="0.01", is_crypto=True)]},
        retrieved_at=NOW,
    )

    usdt = report.wallet("USDT")
    assert usdt is not None
    assert usdt.balance == Decimal("100.25")
    assert usdt.locked == Decimal("10.25")
    assert usdt.staked == Decimal("0.0")
    assert usdt.converted_balance == Decimal("100.25")
    assert usdt.reference_currency == "ngn"
    assert report.wallet("btc").is_crypto is True
    assert report.retrieved_at == NOW
    assert report.spendable_balance_verified is False
    assert report.api_key_write_permissions_verified is False
    assert report.eligible_for_mandate_snapshot is False
    assert "quidax_spendable_balance_semantics_not_verified" in report.blocking_reasons
    assert "quidax_api_key_permissions_not_introspectable" in report.blocking_reasons
    assert not hasattr(usdt, "available_balance")
    assert not hasattr(usdt, "deposit_address")
    assert not hasattr(usdt, "destination_tag")


def test_wallet_inventory_accepts_client_extracted_list_and_requires_list_shape():
    direct = parse_quidax_wallet_inventory([wallet()], retrieved_at=NOW)
    assert direct.wallet("usdt") is not None
    with pytest.raises(QuidaxAccountDataError, match="wallet data must be a list"):
        parse_quidax_wallet_inventory({"status": "success", "data": {"wallet": []}}, retrieved_at=NOW)

    malformed = wallet()
    del malformed["is_crypto"]
    with pytest.raises(QuidaxAccountDataError, match="is_crypto must be a boolean"):
        parse_quidax_wallet_inventory({"status": "success", "data": [malformed]}, retrieved_at=NOW)


@pytest.mark.parametrize("field,value", [
    ("balance", "-1"),
    ("locked", "NaN"),
    ("staked", "Infinity"),
    ("converted_balance", "not-a-number"),
])
def test_wallet_inventory_rejects_invalid_or_negative_decimal_components(field, value):
    row = wallet()
    row[field] = value
    with pytest.raises(QuidaxAccountDataError):
        parse_quidax_wallet_inventory({"status": "success", "data": [row]}, retrieved_at=NOW)


def test_wallet_inventory_rejects_duplicate_currency_rows():
    with pytest.raises(ValueError, match="duplicate currencies"):
        parse_quidax_wallet_inventory(
            {"status": "success", "data": [wallet(), wallet("usdt")]},
            retrieved_at=NOW,
        )


def test_wallet_inventory_rejects_bad_timestamp_and_failed_provider_response():
    row = wallet()
    row["updated_at"] = "2026-12-26T09:00:00"
    with pytest.raises(QuidaxAccountDataError, match="timezone"):
        parse_quidax_wallet_inventory({"status": "success", "data": [row]}, retrieved_at=NOW)

    with pytest.raises(QuidaxAccountDataError, match="not a successful"):
        parse_quidax_wallet_inventory({"status": "error", "data": []}, retrieved_at=NOW)


def test_quidax_execution_capabilities_fail_closed_on_current_documented_api():
    capabilities = QuidaxOrderExecutionCapabilities()

    assert capabilities.create_order_documented is True
    assert capabilities.client_order_id_parameter_documented is False
    assert capabilities.idempotency_key_documented is False
    assert capabilities.lookup_by_client_order_id_documented is False
    assert capabilities.limit_order_cancel_documented is True
    assert capabilities.market_order_cancel_documented is False
    assert capabilities.api_key_permission_introspection_documented is False
    assert capabilities.live_execution_qualified is False
    assert capabilities.eligible_live_order_types == ("limit",)
    assert "quidax_client_order_id_not_documented" in capabilities.blocking_reasons
    assert "quidax_idempotency_contract_not_documented" in capabilities.blocking_reasons
    assert "quidax_api_key_permission_introspection_not_documented" in capabilities.blocking_reasons
    with pytest.raises(QuidaxLiveExecutionNotQualified, match="not qualified"):
        capabilities.require_live_execution_qualified()
    with pytest.raises(QuidaxLiveExecutionNotQualified, match="not qualified"):
        capabilities.require_order_type_supported("limit")


def test_quidax_execution_can_only_be_qualified_after_vendor_capability_evidence():
    hypothetical_verified = QuidaxOrderExecutionCapabilities(
        client_order_id_parameter_documented=True,
        idempotency_key_documented=True,
        lookup_by_client_order_id_documented=True,
        api_key_permission_introspection_documented=True,
    )
    assert hypothetical_verified.live_execution_qualified is True
    hypothetical_verified.require_live_execution_qualified()
    hypothetical_verified.require_order_type_supported("limit")
    with pytest.raises(QuidaxLiveExecutionNotQualified, match="not qualified"):
        hypothetical_verified.require_order_type_supported("market")


def test_quidax_capability_evidence_fields_are_strict_booleans():
    with pytest.raises(TypeError, match="must be a boolean"):
        QuidaxOrderExecutionCapabilities(
            client_order_id_parameter_documented="yes",
        )
