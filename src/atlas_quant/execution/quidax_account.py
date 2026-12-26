"""Quidax wallet normalization and live-execution qualification.

This module preserves venue-reported balances without inferring spendable
funds. It also keeps live order routing blocked while Quidax's documented API
does not expose a client-order idempotency/reference field or lookup-by-client
identifier contract.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal


class QuidaxAccountDataError(ValueError):
    """Quidax account data cannot be safely normalized."""


class QuidaxLiveExecutionNotQualified(RuntimeError):
    """Documented Quidax execution capabilities do not satisfy Atlas safety needs."""


def _timestamp(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _decimal(value: object, field_name: str) -> Decimal:
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        raise QuidaxAccountDataError(f"{field_name} must be a decimal string or number")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise QuidaxAccountDataError(f"{field_name} is not a valid decimal") from exc
    if not amount.is_finite() or amount < 0:
        raise QuidaxAccountDataError(f"{field_name} must be finite and non-negative")
    return amount


def _required_text(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise QuidaxAccountDataError(f"wallet {key} must be a non-empty string")
    return value.strip()


def _parse_optional_time(value: object, field_name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise QuidaxAccountDataError(f"{field_name} must be an ISO-8601 timestamp or null")
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise QuidaxAccountDataError(f"{field_name} is not a valid ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise QuidaxAccountDataError(f"{field_name} must include a timezone")
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class QuidaxWalletBalance:
    """Raw balance components for one Quidax wallet.

    No spendable/available amount is derived. balance, locked and staked are
    preserved as independent provider fields.
    """

    wallet_id: str
    currency: str
    balance: Decimal
    locked: Decimal
    staked: Decimal
    converted_balance: Decimal | None
    reference_currency: str | None
    is_crypto: bool
    created_at: datetime | None
    updated_at: datetime | None

    def __post_init__(self) -> None:
        for field_name in ("wallet_id", "currency"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must not be empty")
        if self.currency != self.currency.lower():
            raise ValueError("currency must be normalized to lowercase")
        for field_name in ("balance", "locked", "staked"):
            value = getattr(self, field_name)
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError(f"{field_name} must be a finite non-negative Decimal")
        if self.converted_balance is not None:
            if (
                not isinstance(self.converted_balance, Decimal)
                or not self.converted_balance.is_finite()
                or self.converted_balance < 0
            ):
                raise ValueError("converted_balance must be finite and non-negative")
        if self.reference_currency is not None:
            if not isinstance(self.reference_currency, str) or not self.reference_currency.strip():
                raise ValueError("reference_currency must be non-empty when present")
        if not isinstance(self.is_crypto, bool):
            raise TypeError("is_crypto must be a boolean")
        if self.created_at is not None:
            object.__setattr__(self, "created_at", _timestamp(self.created_at, "created_at"))
        if self.updated_at is not None:
            object.__setattr__(self, "updated_at", _timestamp(self.updated_at, "updated_at"))


@dataclass(frozen=True, slots=True)
class QuidaxWalletInventory:
    """Immutable wallet inventory with an explicit non-tradable qualification state."""

    retrieved_at: datetime
    wallets: tuple[QuidaxWalletBalance, ...]
    data_source: Literal["quidax_authenticated_wallet_read"] = "quidax_authenticated_wallet_read"
    spendable_balance_verified: bool = False
    api_key_write_permissions_verified: bool = False
    eligible_for_mandate_snapshot: bool = False
    blocking_reasons: tuple[str, ...] = (
        "quidax_spendable_balance_semantics_not_verified",
        "quidax_api_key_permissions_not_introspectable",
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "retrieved_at", _timestamp(self.retrieved_at, "retrieved_at"))
        if not isinstance(self.wallets, tuple):
            raise TypeError("wallets must be an immutable tuple")
        currencies = [wallet.currency for wallet in self.wallets]
        if len(currencies) != len(set(currencies)):
            raise ValueError("wallet inventory cannot contain duplicate currencies")
        if self.eligible_for_mandate_snapshot:
            raise ValueError("Quidax wallet inventory cannot authorize a mandate snapshot")
        if self.spendable_balance_verified or self.api_key_write_permissions_verified:
            raise ValueError("Quidax read-only inventory cannot assert unverified account capabilities")

    def wallet(self, currency: str) -> QuidaxWalletBalance | None:
        """Return one wallet by normalized currency code."""
        normalized = currency.strip().lower()
        return next((wallet for wallet in self.wallets if wallet.currency == normalized), None)


@dataclass(frozen=True, slots=True)
class QuidaxOrderExecutionCapabilities:
    """Explicit record of documented (not assumed) Quidax order semantics."""

    create_order_documented: bool = True
    limit_order_cancel_documented: bool = True
    market_order_cancel_documented: bool = False
    client_order_id_parameter_documented: bool = False
    idempotency_key_documented: bool = False
    lookup_by_client_order_id_documented: bool = False
    api_key_permission_introspection_documented: bool = False

    def __post_init__(self) -> None:
        for field_name in (
            "create_order_documented",
            "limit_order_cancel_documented",
            "market_order_cancel_documented",
            "client_order_id_parameter_documented",
            "idempotency_key_documented",
            "lookup_by_client_order_id_documented",
            "api_key_permission_introspection_documented",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise TypeError(f"{field_name} must be a boolean")

    @property
    def eligible_live_order_types(self) -> tuple[str, ...]:
        eligible: list[str] = []
        if self.create_order_documented and self.limit_order_cancel_documented:
            eligible.append("limit")
        # Market orders cannot be cancelled through the documented API.
        if self.create_order_documented and self.market_order_cancel_documented:
            eligible.append("market")
        return tuple(eligible)

    @property
    def live_execution_qualified(self) -> bool:
        return all((
            self.create_order_documented,
            bool(self.eligible_live_order_types),
            self.client_order_id_parameter_documented,
            self.idempotency_key_documented,
            self.lookup_by_client_order_id_documented,
            self.api_key_permission_introspection_documented,
        ))

    def require_order_type_supported(self, order_type: str) -> None:
        self.require_live_execution_qualified()
        if order_type not in self.eligible_live_order_types:
            raise QuidaxLiveExecutionNotQualified(
                f"Quidax order type {order_type!r} is not qualified for Atlas live execution"
            )

    @property
    def blocking_reasons(self) -> tuple[str, ...]:
        reasons: list[str] = []
        if not self.create_order_documented:
            reasons.append("quidax_order_creation_not_documented")
        if not self.client_order_id_parameter_documented:
            reasons.append("quidax_client_order_id_not_documented")
        if not self.idempotency_key_documented:
            reasons.append("quidax_idempotency_contract_not_documented")
        if not self.lookup_by_client_order_id_documented:
            reasons.append("quidax_lookup_by_client_order_id_not_documented")
        if not self.api_key_permission_introspection_documented:
            reasons.append("quidax_api_key_permission_introspection_not_documented")
        if not self.market_order_cancel_documented:
            reasons.append("quidax_market_order_cancellation_not_documented")
        return tuple(reasons)

    def require_live_execution_qualified(self) -> None:
        """Fail closed until the provider contract meets the Atlas adapter requirements."""
        if not self.live_execution_qualified:
            raise QuidaxLiveExecutionNotQualified(
                "Quidax live execution is not qualified: " + ", ".join(self.blocking_reasons)
            )


def parse_quidax_wallet_inventory(
    payload: object,
    *,
    retrieved_at: datetime,
) -> QuidaxWalletInventory:
    """Normalize the documented Quidax wallet response without deriving availability.

    Expected shape is a JSON object with status=success and data as a wallet list.
    User identity, email, deposit addresses and destination tags are intentionally
    excluded from the normalized account snapshot.
    """
    instant = _timestamp(retrieved_at, "retrieved_at")
    if isinstance(payload, Mapping):
        if payload.get("status") not in {None, "success"}:
            raise QuidaxAccountDataError("Quidax wallet response is not successful")
        raw_wallets = payload.get("data")
    else:
        # QuidaxReadOnlyClient.fetch_wallets() returns the extracted data list.
        raw_wallets = payload
    if not isinstance(raw_wallets, Sequence) or isinstance(raw_wallets, (str, bytes)):
        raise QuidaxAccountDataError("Quidax wallet data must be a list")
    wallets: list[QuidaxWalletBalance] = []
    for index, raw in enumerate(raw_wallets):
        if not isinstance(raw, Mapping):
            raise QuidaxAccountDataError(f"wallet row {index} must be an object")
        currency = _required_text(raw, "currency").lower()
        wallet_id = _required_text(raw, "id")
        is_crypto = raw.get("is_crypto")
        if not isinstance(is_crypto, bool):
            raise QuidaxAccountDataError(f"wallet row {index} is_crypto must be a boolean")
        converted = raw.get("converted_balance")
        reference = raw.get("reference_currency")
        wallets.append(QuidaxWalletBalance(
            wallet_id=wallet_id,
            currency=currency,
            balance=_decimal(raw.get("balance"), f"wallet[{currency}].balance"),
            locked=_decimal(raw.get("locked"), f"wallet[{currency}].locked"),
            staked=_decimal(raw.get("staked"), f"wallet[{currency}].staked"),
            converted_balance=(
                _decimal(converted, f"wallet[{currency}].converted_balance")
                if converted is not None else None
            ),
            reference_currency=(
                str(reference).strip().lower()
                if isinstance(reference, str) and reference.strip() else None
            ),
            is_crypto=is_crypto,
            created_at=_parse_optional_time(raw.get("created_at"), f"wallet[{currency}].created_at"),
            updated_at=_parse_optional_time(raw.get("updated_at"), f"wallet[{currency}].updated_at"),
        ))
    return QuidaxWalletInventory(retrieved_at=instant, wallets=tuple(wallets))
