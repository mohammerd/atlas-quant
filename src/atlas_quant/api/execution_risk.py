"""Trusted valuation primitives for Binance Spot account risk.

This module converts a signed Binance Spot account response and fresh,
environment-pinned mark prices into quote-currency exposures. It is deliberately
a pure host-side boundary: HTTP request bodies and agent output must never be
used as account balances, marks, daily-loss data or order counts.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from atlas_quant.execution.binance_readonly import BinanceSpotPriceSnapshot
from atlas_quant.execution.mandates import MandateAccountSnapshot
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import CashBalance, PortfolioSnapshot, Position
from atlas_quant.paper.risk import MarketDataStatus, RiskContext


_SYMBOL = re.compile(r"^[A-Z0-9]{2,20}$")
_INSTRUMENT = re.compile(r"^([A-Z0-9]{2,20})/([A-Z0-9]{2,20})$")
_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")


class SpotValuationError(ValueError):
    """Account, market or valuation evidence is incomplete or inconsistent."""


@dataclass(frozen=True, slots=True)
class SpotAssetBalance:
    """One validated Binance asset balance in its native unit."""

    asset: str
    available: Decimal
    locked: Decimal

    @property
    def total(self) -> Decimal:
        return self.available + self.locked


@dataclass(frozen=True, slots=True)
class SpotAssetValuation:
    """One account asset marked into the mandate quote currency."""

    asset: str
    available_quantity: Decimal
    locked_quantity: Decimal
    unit_price: Decimal
    available_value: Decimal
    total_value: Decimal


@dataclass(frozen=True, slots=True)
class BinanceSpotAccountValuation:
    """Quote-currency valuation of one account and one requested instrument.

    Gross exposure includes all non-quote assets at their full total balances.
    Sellable position value uses only free base-asset units; locked units are
    unavailable for a new sell until their existing order is resolved.
    """

    account_connection_id: str
    account_credential_fingerprint: str
    instrument_id: str
    quote_currency: str
    captured_at: datetime
    market_data_at: datetime
    current_price: Decimal
    total_equity: Decimal
    available_quote_balance: Decimal
    current_position_quantity: Decimal
    available_position_quantity: Decimal
    current_position_notional: Decimal
    available_position_notional: Decimal
    current_gross_exposure: Decimal
    assets: tuple[SpotAssetValuation, ...]

    def to_mandate_account_snapshot(
        self,
        *,
        daily_loss: Decimal | None,
        orders_today: int | None,
    ) -> MandateAccountSnapshot:
        """Attach separately derived risk-history values to this live valuation.

        daily_loss and orders_today must be obtained by trusted host services
        from persisted, complete account/session history. Passing None preserves
        an unavailable value so mandate authorization can fail closed; this
        method never infers either value from current balances.
        """
        return MandateAccountSnapshot(
            quote_currency=self.quote_currency,
            current_price=self.current_price,
            market_data_at=self.market_data_at,
            available_quote_balance=self.available_quote_balance,
            current_position_notional=self.current_position_notional,
            current_gross_exposure=self.current_gross_exposure,
            daily_loss=daily_loss,
            orders_today=orders_today,
            account_connection_id=self.account_connection_id,
            account_credential_fingerprint=self.account_credential_fingerprint,
            available_position_notional=self.available_position_notional,
        )


def _parse_decimal(value: object, field: str, *, allow_zero: bool) -> Decimal:
    if isinstance(value, bool) or value is None or isinstance(value, float):
        raise SpotValuationError(f"{field} must be an exact decimal string or integer")
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise SpotValuationError(f"{field} is not a valid decimal") from None
    if not parsed.is_finite() or parsed < 0 or (not allow_zero and parsed == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise SpotValuationError(f"{field} must be finite and {qualifier}")
    return parsed


def _normalize_utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SpotValuationError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _instrument_parts(instrument_id: str, quote_currency: str) -> tuple[str, str, str]:
    if not isinstance(instrument_id, str):
        raise SpotValuationError("instrument_id must use BASE/QUOTE notation")
    match = _INSTRUMENT.fullmatch(instrument_id.upper())
    if match is None:
        raise SpotValuationError("instrument_id must use canonical BASE/QUOTE notation")
    base, quote = match.groups()
    if quote != quote_currency:
        raise SpotValuationError("instrument quote currency does not match the mandate")
    return base, quote, base + quote


def _account_balances(account: Mapping[str, object]) -> tuple[SpotAssetBalance, ...]:
    if account.get("accountType") != "SPOT" or account.get("canTrade") is not True:
        raise SpotValuationError("a trade-enabled Binance Spot account is required")
    permissions = account.get("permissions")
    if permissions is not None:
        if not isinstance(permissions, list) or "SPOT" not in permissions:
            raise SpotValuationError("Binance account permissions do not confirm SPOT access")
    raw_balances = account.get("balances")
    if not isinstance(raw_balances, list):
        raise SpotValuationError("Binance account response omitted its balances list")

    result: list[SpotAssetBalance] = []
    seen: set[str] = set()
    for index, row in enumerate(raw_balances):
        if not isinstance(row, Mapping):
            raise SpotValuationError(f"Binance balance row {index} is malformed")
        asset = row.get("asset")
        if not isinstance(asset, str) or not _SYMBOL.fullmatch(asset):
            raise SpotValuationError(f"Binance balance row {index} has an invalid asset code")
        if asset in seen:
            raise SpotValuationError(f"Binance returned duplicate {asset} balances")
        seen.add(asset)
        available = _parse_decimal(row.get("free"), f"{asset}.free", allow_zero=True)
        locked = _parse_decimal(row.get("locked"), f"{asset}.locked", allow_zero=True)
        if available + locked == 0:
            continue
        result.append(SpotAssetBalance(asset=asset, available=available, locked=locked))
    return tuple(result)


def required_binance_spot_symbols(
    account: Mapping[str, object],
    *,
    instrument_id: str,
    quote_currency: str,
) -> tuple[str, ...]:
    """Return all direct quote-market symbols needed to value the whole account."""
    if not isinstance(quote_currency, str) or not _SYMBOL.fullmatch(quote_currency):
        raise SpotValuationError("quote_currency must be an uppercase asset code")
    base, quote, target_symbol = _instrument_parts(instrument_id, quote_currency)
    balances = _account_balances(account)
    symbols = {
        balance.asset + quote
        for balance in balances
        if balance.asset != quote
    }
    symbols.add(target_symbol)
    # The base symbol is required even when the account currently holds no base
    # units, because the proposed order still needs an executable reference mark.
    if base == quote:
        raise SpotValuationError("base and quote assets must be different")
    return tuple(sorted(symbols))


def build_binance_spot_account_valuation(
    account: Mapping[str, object],
    price_snapshot: BinanceSpotPriceSnapshot,
    *,
    instrument_id: str,
    quote_currency: str,
    account_connection_id: str,
    account_credential_fingerprint: str,
    now: datetime,
    max_market_data_age_seconds: int,
) -> BinanceSpotAccountValuation:
    """Build a strict, quote-currency valuation from trusted Binance evidence.

    Every non-zero non-quote asset must have a direct BASE/QUOTE mark. The
    supplied price snapshot must be tagged Testnet. No unpriced asset,
    malformed balance, stale mark or mismatched account identity is skipped.
    """
    if not isinstance(account_connection_id, str) or not account_connection_id.strip():
        raise SpotValuationError("account_connection_id is required")
    if not isinstance(account_credential_fingerprint, str) or not _FINGERPRINT.fullmatch(
        account_credential_fingerprint
    ):
        raise SpotValuationError("account_credential_fingerprint must be a SHA-256 digest")
    if isinstance(max_market_data_age_seconds, bool) or not isinstance(
        max_market_data_age_seconds, int
    ) or max_market_data_age_seconds < 1:
        raise SpotValuationError("max_market_data_age_seconds must be a positive integer")

    if not isinstance(price_snapshot, BinanceSpotPriceSnapshot):
        raise SpotValuationError("a trusted Binance Spot price snapshot is required")
    if price_snapshot.environment != "testnet":
        raise SpotValuationError("risk valuation accepts Binance Spot Testnet marks only")
    captured = _normalize_utc(now, "now")
    mark_time = _normalize_utc(price_snapshot.retrieved_at, "price_snapshot.retrieved_at")
    age = (captured - mark_time).total_seconds()
    if age < 0 or age > max_market_data_age_seconds:
        raise SpotValuationError("Binance Spot marks are future-dated or stale")

    if not isinstance(quote_currency, str) or not _SYMBOL.fullmatch(quote_currency):
        raise SpotValuationError("quote_currency must be an uppercase asset code")
    base_asset, quote_asset, target_symbol = _instrument_parts(
        instrument_id, quote_currency
    )
    balances = _account_balances(account)

    normalized_prices = price_snapshot.as_mapping()
    if target_symbol not in normalized_prices:
        raise SpotValuationError(f"fresh {target_symbol} mark is required")

    asset_values: list[SpotAssetValuation] = []
    equity = Decimal("0")
    gross_exposure = Decimal("0")
    quote_available = Decimal("0")
    target_total = Decimal("0")
    target_available = Decimal("0")
    target_price = normalized_prices[target_symbol]

    for balance in balances:
        if balance.asset == quote_asset:
            unit_price = Decimal("1")
        else:
            symbol = balance.asset + quote_asset
            unit_price = normalized_prices.get(symbol)
            if unit_price is None:
                raise SpotValuationError(
                    f"cannot value {balance.asset}: a fresh {symbol} mark is required"
                )
        available_value = balance.available * unit_price
        total_value = balance.total * unit_price
        equity += total_value
        if balance.asset != quote_asset:
            gross_exposure += total_value
        else:
            quote_available = balance.available
        if balance.asset == base_asset:
            target_total = balance.total
            target_available = balance.available
        asset_values.append(SpotAssetValuation(
            asset=balance.asset,
            available_quantity=balance.available,
            locked_quantity=balance.locked,
            unit_price=unit_price,
            available_value=available_value,
            total_value=total_value,
        ))

    return BinanceSpotAccountValuation(
        account_connection_id=account_connection_id,
        account_credential_fingerprint=account_credential_fingerprint,
        instrument_id=f"{base_asset}/{quote_asset}",
        quote_currency=quote_asset,
        captured_at=captured,
        market_data_at=mark_time,
        current_price=target_price,
        total_equity=equity,
        available_quote_balance=quote_available,
        current_position_quantity=target_total,
        available_position_quantity=target_available,
        current_position_notional=target_total * target_price,
        available_position_notional=target_available * target_price,
        current_gross_exposure=gross_exposure,
        assets=tuple(sorted(asset_values, key=lambda item: item.asset)),
    )


def build_binance_spot_risk_portfolio(
    valuation: BinanceSpotAccountValuation,
    *,
    snapshot_id: str | None = None,
) -> PortfolioSnapshot:
    """Convert complete Testnet balances into a risk-only portfolio snapshot.

    Quantities use total balances for exposure and separate available quantities
    for sell gates, so exchange-locked base units remain in gross exposure but
    cannot be offered for a new sell. Average-entry and PnL fields are neutral
    mark-to-market placeholders because this snapshot is exclusively for the
    RiskEngine; it must not be used for performance or cost-basis reporting.
    """
    if not isinstance(valuation, BinanceSpotAccountValuation):
        raise TypeError("valuation must be a BinanceSpotAccountValuation")
    quote_asset = valuation.quote_currency
    quote_balance = next(
        (item for item in valuation.assets if item.asset == quote_asset),
        None,
    )
    cash = CashBalance(
        currency=quote_asset,
        settled_amount=(
            quote_balance.available_quantity + quote_balance.locked_quantity
            if quote_balance is not None
            else Decimal("0")
        ),
        reserved_amount=(
            quote_balance.locked_quantity if quote_balance is not None else Decimal("0")
        ),
    )
    positions: list[Position] = []
    for asset in valuation.assets:
        if asset.asset == quote_asset:
            continue
        total_quantity = asset.available_quantity + asset.locked_quantity
        if total_quantity <= 0:
            continue
        positions.append(
            Position(
                instrument_id=f"{asset.asset}/{quote_asset}",
                asset_class=AssetClass.CRYPTO,
                quantity=total_quantity,
                available_quantity=asset.available_quantity,
                average_entry_price=asset.unit_price,
                mark_price=asset.unit_price,
                quote_currency=quote_asset,
                marked_at=valuation.market_data_at,
            )
        )
    return PortfolioSnapshot(
        snapshot_id=snapshot_id or str(uuid4()),
        captured_at=valuation.captured_at,
        base_currency=quote_asset,
        cash_balances=(cash,),
        positions=tuple(sorted(positions, key=lambda item: item.instrument_id)),
        equity=valuation.total_equity,
        gross_exposure=valuation.current_gross_exposure,
        realized_pnl=Decimal("0"),
        unrealized_pnl=Decimal("0"),
    )


def build_binance_testnet_risk_context(
    valuation: BinanceSpotAccountValuation,
    *,
    session_start_equity: Decimal,
    peak_equity: Decimal,
    recent_order_times: tuple[datetime, ...],
    manual_halt: bool = False,
    manual_halt_reason: str | None = None,
    snapshot_id: str | None = None,
) -> RiskContext:
    """Build a Testnet RiskContext from trusted account/market and history inputs.

    Session equity, peak equity and recent order timestamps must be supplied by
    trusted persisted host services. No request-body or agent-provided values
    are accepted by this helper.
    """
    if not isinstance(recent_order_times, tuple):
        raise TypeError("recent_order_times must be a tuple")
    portfolio = build_binance_spot_risk_portfolio(
        valuation,
        snapshot_id=snapshot_id,
    )
    return RiskContext(
        portfolio=portfolio,
        now=valuation.captured_at,
        market_data_status=MarketDataStatus.VALID,
        market_data_timestamp=valuation.market_data_at,
        session_start_equity=session_start_equity,
        peak_equity=peak_equity,
        recent_order_times=recent_order_times,
        manual_halt=manual_halt,
        manual_halt_reason=manual_halt_reason,
    )
