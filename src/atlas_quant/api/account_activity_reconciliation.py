"""Fail-closed reconciliation of Binance Spot activity against a daily baseline.

This module is a pure evidence checker. It does not authorize orders, contact an
exchange, or treat a symbol-scoped query as account-wide history. A trusted host
must set account_scope_complete only after it has independently enumerated and
queried the complete Spot symbol universe for the requested window.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_ASSET = re.compile(r"^[A-Z0-9]{2,20}$")
_INSTRUMENT = re.compile(r"^([A-Z0-9]{2,20})/([A-Z0-9]{2,20})$")
_SYMBOL = re.compile(r"^[A-Z0-9]{4,32}$")


class ActivityReconciliationError(ValueError):
    """An activity event or balance input is malformed or contradictory."""


@dataclass(frozen=True, slots=True)
class SymbolActivityEvidence:
    """Bounded order/fill history and explicit coverage for one Spot symbol."""

    symbol: str
    orders_complete: bool
    fills_complete: bool
    orders: tuple[Mapping[str, object], ...]
    fills: tuple[Mapping[str, object], ...]


@dataclass(frozen=True, slots=True)
class BalanceDifference:
    """One asset whose observed closing balance differs from reconstructed funds."""

    asset: str
    expected: Decimal
    observed: Decimal


@dataclass(frozen=True, slots=True)
class DailyAccountActivityReconciliation:
    """Result for one credential-bound baseline-to-current account interval."""

    quote_currency: str
    start_time_ms: int
    end_time_ms: int
    required_symbols: tuple[str, ...]
    missing_symbols: tuple[str, ...]
    incomplete_symbols: tuple[str, ...]
    order_count_candidate: int
    balance_differences: tuple[BalanceDifference, ...]
    account_scope_complete: bool
    rejection_codes: tuple[str, ...]
    daily_loss: Decimal | None
    orders_today: int | None

    @property
    def activity_complete(self) -> bool:
        """Whether each required symbol has complete order and fill pagination."""
        return not self.missing_symbols and not self.incomplete_symbols

    @property
    def balances_reconciled(self) -> bool:
        """Whether baseline plus observed fills exactly explain current balances."""
        return not self.balance_differences

    @property
    def risk_evidence_available(self) -> bool:
        """Only complete symbol scope and exact balance reconciliation yield risk data."""
        return (
            self.account_scope_complete
            and self.activity_complete
            and self.balances_reconciled
            and self.daily_loss is not None
            and self.orders_today is not None
        )


def _decimal(value: object, field: str, *, allow_zero: bool = True) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float) or value is None:
        raise ActivityReconciliationError(f"{field} must be an exact decimal string or integer")
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ActivityReconciliationError(f"{field} is not a valid decimal") from None
    if not parsed.is_finite() or parsed < 0 or (not allow_zero and parsed == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ActivityReconciliationError(f"{field} must be finite and {qualifier}")
    return parsed


def _timestamp(value: object, field: str, *, start_ms: int, end_ms: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ActivityReconciliationError(f"{field} must be an integer millisecond timestamp")
    if not start_ms <= value <= end_ms:
        raise ActivityReconciliationError(f"{field} is outside the requested activity window")
    return value


def _identifier(value: object, field: str) -> int:
    if isinstance(value, bool) or isinstance(value, float) or value is None:
        raise ActivityReconciliationError(f"{field} must be an integer identifier")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ActivityReconciliationError(f"{field} must be an integer identifier") from None
    if parsed < 0 or str(parsed) != str(value):
        raise ActivityReconciliationError(f"{field} must be a canonical non-negative identifier")
    return parsed


def _asset(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ASSET.fullmatch(value):
        raise ActivityReconciliationError(f"{field} must be an uppercase asset code")
    return value


def _baseline_balances(rows: Sequence[Mapping[str, object]]) -> dict[str, Decimal]:
    result: dict[str, Decimal] = {}
    for index, row in enumerate(rows):
        asset = _asset(row.get("asset"), f"baseline assets[{index}].asset")
        if asset in result:
            raise ActivityReconciliationError(f"baseline contains duplicate {asset} balances")
        total_value = row.get("total")
        if total_value is None:
            available = row.get("available", row.get("available_quantity"))
            locked = row.get("locked", row.get("locked_quantity"))
            if available is None or locked is None:
                raise ActivityReconciliationError(
                    f"baseline {asset} balance requires total or available and locked quantities"
                )
            total = _decimal(available, f"baseline {asset}.available") + _decimal(
                locked, f"baseline {asset}.locked"
            )
        else:
            total = _decimal(total_value, f"baseline {asset}.total")
        result[asset] = total
    return result


def _current_balances(account: Mapping[str, object]) -> dict[str, Decimal]:
    if account.get("accountType") != "SPOT" or account.get("canTrade") is not True:
        raise ActivityReconciliationError("a trade-enabled Binance Spot account is required")
    permissions = account.get("permissions")
    if permissions is not None and (
        not isinstance(permissions, list) or "SPOT" not in permissions
    ):
        raise ActivityReconciliationError("Binance account permissions do not confirm SPOT access")
    raw = account.get("balances")
    if not isinstance(raw, list):
        raise ActivityReconciliationError("current account response omitted its balances list")

    result: dict[str, Decimal] = {}
    for index, row in enumerate(raw):
        if not isinstance(row, Mapping):
            raise ActivityReconciliationError(f"current balances[{index}] is malformed")
        asset = _asset(row.get("asset"), f"current balances[{index}].asset")
        if asset in result:
            raise ActivityReconciliationError(f"current account contains duplicate {asset} balances")
        free = _decimal(row.get("free"), f"current {asset}.free")
        locked = _decimal(row.get("locked"), f"current {asset}.locked")
        total = free + locked
        if total:
            result[asset] = total
    return result


def _required_symbols(
    baseline: Mapping[str, Decimal],
    current: Mapping[str, Decimal],
    *,
    allowed_instrument_ids: Sequence[str],
    quote_currency: str,
    spot_symbol_universe: Mapping[str, tuple[str, str]] | None,
) -> tuple[str, ...]:
    if not _ASSET.fullmatch(quote_currency):
        raise ActivityReconciliationError("quote_currency must be an uppercase asset code")

    symbols = (
        set(spot_symbol_universe)
        if spot_symbol_universe is not None
        else {
            f"{asset}{quote_currency}"
            for asset in set(baseline) | set(current)
            if asset != quote_currency
        }
    )
    if spot_symbol_universe is not None:
        for symbol, pair in spot_symbol_universe.items():
            if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
                raise ActivityReconciliationError("Spot symbol universe contains an invalid symbol")
            if (
                not isinstance(pair, tuple)
                or len(pair) != 2
                or _asset(pair[0], "Spot base asset") + _asset(pair[1], "Spot quote asset") != symbol
            ):
                raise ActivityReconciliationError(
                    f"Spot symbol universe entry {symbol} has an invalid asset pair"
                )
    for index, instrument_id in enumerate(allowed_instrument_ids):
        if not isinstance(instrument_id, str):
            raise ActivityReconciliationError(f"allowed instruments[{index}] is invalid")
        match = _INSTRUMENT.fullmatch(instrument_id)
        if match is None:
            raise ActivityReconciliationError(
                f"allowed instruments[{index}] must use BASE/QUOTE notation"
            )
        base, quote = match.groups()
        if base == quote or quote != quote_currency:
            raise ActivityReconciliationError(
                f"allowed instruments[{index}] must use the mandate quote currency"
            )
        symbol = f"{base}{quote}"
        if spot_symbol_universe is not None and symbol not in spot_symbol_universe:
            raise ActivityReconciliationError(
                f"mandate instrument {instrument_id} is not in the current Spot symbol universe"
            )
        symbols.add(symbol)

    for symbol in symbols:
        if not _SYMBOL.fullmatch(symbol):
            raise ActivityReconciliationError("a required Spot symbol is malformed")
    return tuple(sorted(symbols))


def _apply_symbol_activity(
    symbol: str,
    evidence: SymbolActivityEvidence,
    *,
    base_asset: str,
    quote_asset: str,
    start_time_ms: int,
    end_time_ms: int,
    deltas: dict[str, Decimal],
) -> int:
    if evidence.symbol != symbol or not _SYMBOL.fullmatch(evidence.symbol):
        raise ActivityReconciliationError("activity evidence symbol does not match its key")
    deltas.setdefault(base_asset, Decimal(0))
    deltas.setdefault(quote_asset, Decimal(0))

    orders_by_id: dict[int, Mapping[str, object]] = {}
    for row in evidence.orders:
        if row.get("symbol") != symbol:
            raise ActivityReconciliationError("order history contains an unexpected symbol")
        order_id = _identifier(row.get("orderId"), "orderId")
        _timestamp(row.get("time"), "order.time", start_ms=start_time_ms, end_ms=end_time_ms)
        previous = orders_by_id.get(order_id)
        if previous is not None and dict(previous) != dict(row):
            raise ActivityReconciliationError("order history contains conflicting duplicate orders")
        orders_by_id[order_id] = row

    fills_by_id: dict[int, Mapping[str, object]] = {}
    for row in evidence.fills:
        if row.get("symbol") != symbol:
            raise ActivityReconciliationError("fill history contains an unexpected symbol")
        trade_id = _identifier(row.get("id"), "trade id")
        order_id = _identifier(row.get("orderId"), "fill orderId")
        _timestamp(row.get("time"), "fill.time", start_ms=start_time_ms, end_ms=end_time_ms)
        previous = fills_by_id.get(trade_id)
        if previous is not None:
            if dict(previous) != dict(row):
                raise ActivityReconciliationError("fill history contains conflicting duplicate trades")
            continue
        if order_id not in orders_by_id:
            raise ActivityReconciliationError("a fill does not match a complete order-history record")

        quantity = _decimal(row.get("qty"), "fill.qty", allow_zero=False)
        quote_quantity = _decimal(row.get("quoteQty"), "fill.quoteQty", allow_zero=False)
        commission = _decimal(row.get("commission"), "fill.commission")
        commission_asset = _asset(row.get("commissionAsset"), "fill.commissionAsset")
        is_buyer = row.get("isBuyer")
        if not isinstance(is_buyer, bool):
            raise ActivityReconciliationError("fill.isBuyer must be a boolean")

        deltas[base_asset] = deltas.get(base_asset, Decimal(0)) + (
            quantity if is_buyer else -quantity
        )
        deltas[quote_asset] = deltas.get(quote_asset, Decimal(0)) + (
            -quote_quantity if is_buyer else quote_quantity
        )
        deltas[commission_asset] = deltas.get(commission_asset, Decimal(0)) - commission
        fills_by_id[trade_id] = row

    return len(orders_by_id)


def reconcile_daily_account_activity(
    baseline_assets: Sequence[Mapping[str, object]],
    current_account: Mapping[str, object],
    activity: Sequence[SymbolActivityEvidence],
    *,
    quote_currency: str,
    allowed_instrument_ids: Sequence[str],
    start_time_ms: int,
    end_time_ms: int,
    baseline_equity: Decimal,
    current_equity: Decimal,
    spot_symbol_universe: Mapping[str, tuple[str, str]] | None = None,
) -> DailyAccountActivityReconciliation:
    """Reconcile known Spot symbol histories to the baseline/current asset vectors.

    `spot_symbol_universe` maps each symbol to its (base, quote) assets from the
    trusted exchangeInfo response. When supplied, every listed Spot market must
    have complete order and fill history for this interval; this includes
    unheld, unapproved pairs whose round-trip activity would not change closing
    balances. Without this mapping, only the currently held and mandate symbols
    are checked and daily_loss/orders_today stay unavailable.
    """
    if (
        isinstance(start_time_ms, bool)
        or not isinstance(start_time_ms, int)
        or start_time_ms < 0
        or isinstance(end_time_ms, bool)
        or not isinstance(end_time_ms, int)
        or end_time_ms < start_time_ms
    ):
        raise ActivityReconciliationError("activity window timestamps are invalid")
    if end_time_ms - start_time_ms > 24 * 60 * 60 * 1000:
        raise ActivityReconciliationError("daily activity window must not exceed 24 hours")
    if spot_symbol_universe is not None and not isinstance(spot_symbol_universe, Mapping):
        raise ActivityReconciliationError("spot_symbol_universe must be a trusted symbol mapping")
    if spot_symbol_universe is not None and not spot_symbol_universe:
        raise ActivityReconciliationError("spot_symbol_universe must not be empty")

    baseline = _baseline_balances(baseline_assets)
    current = _current_balances(current_account)
    required = _required_symbols(
        baseline,
        current,
        allowed_instrument_ids=allowed_instrument_ids,
        quote_currency=quote_currency,
        spot_symbol_universe=spot_symbol_universe,
    )

    activity_by_symbol: dict[str, SymbolActivityEvidence] = {}
    for item in activity:
        if not isinstance(item, SymbolActivityEvidence):
            raise ActivityReconciliationError("activity entries must be SymbolActivityEvidence")
        if not isinstance(item.symbol, str) or not _SYMBOL.fullmatch(item.symbol):
            raise ActivityReconciliationError("activity evidence contains an invalid symbol")
        if item.symbol in activity_by_symbol:
            raise ActivityReconciliationError("activity contains duplicate symbol evidence")
        activity_by_symbol[item.symbol] = item

    if spot_symbol_universe is not None and set(activity_by_symbol).difference(required):
        raise ActivityReconciliationError("activity evidence contains symbols outside the trusted Spot universe")
    missing = tuple(symbol for symbol in required if symbol not in activity_by_symbol)
    incomplete = tuple(
        symbol
        for symbol in required
        if symbol in activity_by_symbol
        and not (
            activity_by_symbol[symbol].orders_complete
            and activity_by_symbol[symbol].fills_complete
        )
    )

    deltas: dict[str, Decimal] = {}
    order_count = 0
    rejections: list[str] = []
    for symbol in required:
        item = activity_by_symbol.get(symbol)
        if item is None:
            continue
        if not isinstance(item.orders_complete, bool) or not isinstance(item.fills_complete, bool):
            raise ActivityReconciliationError("activity completeness flags must be boolean")
        if spot_symbol_universe is not None:
            base_asset, quote_asset = spot_symbol_universe[symbol]
        else:
            base_asset = symbol[:-len(quote_currency)]
            quote_asset = quote_currency
        if (
            not _ASSET.fullmatch(base_asset)
            or not _ASSET.fullmatch(quote_asset)
            or base_asset == quote_asset
        ):
            raise ActivityReconciliationError("required Spot symbol has an invalid asset pair")
        resolved = SymbolActivityEvidence(
            symbol=item.symbol,
            orders_complete=item.orders_complete,
            fills_complete=item.fills_complete,
            orders=item.orders,
            fills=item.fills,
        )
        count = _apply_symbol_activity(
            symbol,
            resolved,
            base_asset=base_asset,
            quote_asset=quote_asset,
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
            deltas=deltas,
        ) if item.orders_complete and item.fills_complete else 0
        # AllOrders and MyTrades are queried per symbol. Fill quote deltas and
        # fees are included only when both feeds are proven complete.
        if count:
            order_count += count
        deltas.setdefault(base_asset, Decimal(0))

    expected = dict(baseline)
    for asset, delta in deltas.items():
        expected[asset] = expected.get(asset, Decimal(0)) + delta

    differences = tuple(
        BalanceDifference(
            asset=asset,
            expected=expected.get(asset, Decimal(0)),
            observed=current.get(asset, Decimal(0)),
        )
        for asset in sorted(set(expected) | set(current))
        if expected.get(asset, Decimal(0)) != current.get(asset, Decimal(0))
    )

    if missing:
        rejections.append("ACTIVITY_SYMBOL_COVERAGE_MISSING")
    if incomplete:
        rejections.append("ACTIVITY_HISTORY_INCOMPLETE")
    if differences:
        rejections.append("ACCOUNT_BALANCE_RECONCILIATION_FAILED")
    account_scope_complete = spot_symbol_universe is not None
    account_scope_complete = spot_symbol_universe is not None
    if not account_scope_complete:
        rejections.append("ACCOUNT_SYMBOL_UNIVERSE_NOT_PROVEN")

    baseline_equity_value = _decimal(baseline_equity, "baseline_equity", allow_zero=False)
    current_equity_value = _decimal(current_equity, "current_equity", allow_zero=False)
    evidence_available = not rejections and account_scope_complete and not differences
    daily_loss = (
        max(Decimal(0), baseline_equity_value - current_equity_value)
        if evidence_available
        else None
    )
    orders_today = order_count if evidence_available else None

    return DailyAccountActivityReconciliation(
        quote_currency=quote_currency,
        start_time_ms=start_time_ms,
        end_time_ms=end_time_ms,
        required_symbols=required,
        missing_symbols=missing,
        incomplete_symbols=incomplete,
        order_count_candidate=order_count,
        balance_differences=differences,
        account_scope_complete=account_scope_complete,
        rejection_codes=tuple(rejections),
        daily_loss=daily_loss,
        orders_today=orders_today,
    )
