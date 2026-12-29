"""Independent pre-trade risk evaluation for Atlas paper trading.

This module evaluates proposals only. It does not place orders and cannot
override Shariah governance decisions.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from atlas_quant.compliance.policy import Side
from atlas_quant.models import AssetClass
from atlas_quant.paper.contracts import OrderIntent, PortfolioSnapshot, RiskDecision, RiskOutcome


class MarketDataStatus(StrEnum):
    VALID = "valid"
    MISSING = "missing"
    STALE = "stale"
    DUPLICATE = "duplicate"
    OUT_OF_ORDER = "out_of_order"
    INVALID = "invalid"


def _require_decimal(
    value: Decimal,
    field_name: str,
    *,
    allow_zero: bool = False,
    max_value: Decimal | None = None,
) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must use Decimal")
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if value < 0 or (not allow_zero and value == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field_name} must be {qualifier}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{field_name} cannot exceed {max_value}")


def _utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class RiskConfig:
    """Hard limits for a long-only, cash-funded paper account."""

    max_order_notional_base: Decimal = Decimal("1000")
    max_instrument_allocation_ratio: Decimal = Decimal("0.20")
    max_gross_exposure_ratio: Decimal = Decimal("1.00")
    max_daily_loss_ratio: Decimal = Decimal("0.02")
    max_drawdown_ratio: Decimal = Decimal("0.10")
    estimated_fee_bps: Decimal = Decimal("10")
    max_market_data_age_seconds: int = 172800
    max_orders_per_hour: int = 8
    cooldown_seconds: int = 30
    version: str = "risk-v1"
    max_asset_class_allocation_ratio: Decimal = Decimal("1.00")

    def __post_init__(self) -> None:
        _require_decimal(self.max_order_notional_base, "max_order_notional_base")
        for field_name in (
            "max_instrument_allocation_ratio",
            "max_asset_class_allocation_ratio",
            "max_gross_exposure_ratio",
            "max_daily_loss_ratio",
            "max_drawdown_ratio",
        ):
            _require_decimal(
                getattr(self, field_name),
                field_name,
                max_value=Decimal("1"),
            )
        for field_name in ("max_daily_loss_ratio", "max_drawdown_ratio"):
            if getattr(self, field_name) == 0:
                raise ValueError(f"{field_name} must be greater than zero")
        _require_decimal(self.estimated_fee_bps, "estimated_fee_bps", allow_zero=True)
        if self.estimated_fee_bps >= Decimal("10000"):
            raise ValueError("estimated_fee_bps must be below 10,000")
        if (
            not isinstance(self.max_market_data_age_seconds, int)
            or isinstance(self.max_market_data_age_seconds, bool)
            or self.max_market_data_age_seconds <= 0
        ):
            raise ValueError("max_market_data_age_seconds must be a positive integer")
        if (
            not isinstance(self.max_orders_per_hour, int)
            or isinstance(self.max_orders_per_hour, bool)
            or self.max_orders_per_hour <= 0
        ):
            raise ValueError("max_orders_per_hour must be a positive integer")
        if (
            not isinstance(self.cooldown_seconds, int)
            or isinstance(self.cooldown_seconds, bool)
            or self.cooldown_seconds < 0
        ):
            raise ValueError("cooldown_seconds must be a non-negative integer")
        if not self.version.strip():
            raise ValueError("version must not be empty")


@dataclass(frozen=True, slots=True)
class RiskContext:
    """Point-in-time account, market-data and circuit-breaker state."""

    portfolio: PortfolioSnapshot
    now: datetime
    market_data_status: MarketDataStatus
    market_data_timestamp: datetime | None
    session_start_equity: Decimal
    peak_equity: Decimal
    fx_rates: tuple[tuple[str, Decimal], ...] = ()
    recent_order_times: tuple[datetime, ...] = ()
    manual_halt: bool = False
    manual_halt_reason: str | None = None
    pending_asset_class_exposure_base: tuple[tuple[AssetClass, Decimal], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.portfolio, PortfolioSnapshot):
            raise TypeError("portfolio must be a PortfolioSnapshot")
        object.__setattr__(self, "now", _utc(self.now, "now"))
        if not isinstance(self.market_data_status, MarketDataStatus):
            raise TypeError("market_data_status must be a MarketDataStatus")
        if self.market_data_timestamp is not None:
            object.__setattr__(
                self,
                "market_data_timestamp",
                _utc(self.market_data_timestamp, "market_data_timestamp"),
            )
        if self.portfolio.captured_at > self.now:
            raise ValueError("portfolio snapshot cannot be from the future")
        _require_decimal(self.session_start_equity, "session_start_equity")
        _require_decimal(self.peak_equity, "peak_equity")
        if self.peak_equity < self.session_start_equity:
            raise ValueError("peak_equity cannot be below session_start_equity")
        if not isinstance(self.fx_rates, tuple):
            raise TypeError("fx_rates must be an immutable tuple of (currency, rate) pairs")
        seen_currencies: set[str] = set()
        for entry in self.fx_rates:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError("each fx_rates entry must be a (currency, rate) pair")
            currency, rate = entry
            if not isinstance(currency, str) or not currency or currency != currency.upper():
                raise ValueError("FX currency codes must be uppercase")
            if currency in seen_currencies:
                raise ValueError(f"duplicate FX rate for {currency}")
            seen_currencies.add(currency)
            _require_decimal(rate, f"fx_rates[{currency}]")
        if not isinstance(self.recent_order_times, tuple):
            raise TypeError("recent_order_times must be an immutable tuple")
        normalized_times = tuple(
            _utc(value, "recent_order_times entry") for value in self.recent_order_times
        )
        object.__setattr__(self, "recent_order_times", normalized_times)
        if not isinstance(self.pending_asset_class_exposure_base, tuple):
            raise TypeError("pending_asset_class_exposure_base must be an immutable tuple")
        pending_classes: set[AssetClass] = set()
        for item in self.pending_asset_class_exposure_base:
            if not isinstance(item, tuple) or len(item) != 2:
                raise ValueError("pending asset-class exposure entries must be (AssetClass, Decimal)")
            asset_class, amount = item
            if not isinstance(asset_class, AssetClass):
                raise TypeError("pending exposure asset class must be an AssetClass")
            if asset_class in pending_classes:
                raise ValueError("pending asset-class exposure cannot contain duplicate classes")
            pending_classes.add(asset_class)
            _require_decimal(amount, f"pending_asset_class_exposure_base[{asset_class.value}]", allow_zero=True)
        if not isinstance(self.manual_halt, bool):
            raise TypeError("manual_halt must be a boolean")
        if self.manual_halt and (
            self.manual_halt_reason is None or not self.manual_halt_reason.strip()
        ):
            raise ValueError("manual_halt_reason is required when manual_halt is active")


class RiskEngine:
    """Evaluate notional, exposure, data quality and account-level circuit breakers."""

    def __init__(self, config: RiskConfig = RiskConfig()) -> None:
        self.config = config

    def evaluate(
        self,
        intent: OrderIntent,
        context: RiskContext,
        *,
        decision_id: str,
    ) -> RiskDecision:
        if not isinstance(intent, OrderIntent):
            raise TypeError("intent must be an OrderIntent")
        if not isinstance(context, RiskContext):
            raise TypeError("context must be a RiskContext")
        if not decision_id.strip() or any(character.isspace() for character in decision_id):
            raise ValueError("decision_id must be a non-empty identifier")

        applied_rules: list[str] = []
        rejection_codes: list[str] = []
        reasons: list[str] = []

        def reject(rule: str, code: str, explanation: str) -> None:
            applied_rules.append(rule)
            rejection_codes.append(code)
            reasons.append(explanation)

        def pass_rule(rule: str) -> None:
            applied_rules.append(rule)

        if context.manual_halt:
            reject(
                "manual_halt",
                "manual_halt_active",
                context.manual_halt_reason or "Manual trading halt is active.",
            )
        else:
            pass_rule("manual_halt")

        status_codes = {
            MarketDataStatus.MISSING: ("market_data_missing", "Market data is missing."),
            MarketDataStatus.STALE: ("market_data_stale", "Market data is marked stale."),
            MarketDataStatus.DUPLICATE: (
                "market_data_duplicate",
                "Duplicate market data was detected.",
            ),
            MarketDataStatus.OUT_OF_ORDER: (
                "market_data_out_of_order",
                "Market data timestamps are out of order.",
            ),
            MarketDataStatus.INVALID: (
                "market_data_invalid",
                "Market data failed validation.",
            ),
        }
        if context.market_data_status is not MarketDataStatus.VALID:
            code, message = status_codes[context.market_data_status]
            reject("market_data_quality", code, message)
        elif context.market_data_timestamp is None:
            reject(
                "market_data_timestamp",
                "market_data_timestamp_missing",
                "A valid market-data timestamp is required.",
            )
        elif context.market_data_timestamp > context.now:
            reject(
                "market_data_timestamp",
                "market_data_timestamp_in_future",
                "Market data cannot be dated in the future.",
            )
        elif (
            context.now - context.market_data_timestamp
            > timedelta(seconds=self.config.max_market_data_age_seconds)
        ):
            reject(
                "market_data_freshness",
                "market_data_stale",
                "Market data exceeds the configured maximum age.",
            )
        else:
            pass_rule("market_data_quality")
            pass_rule("market_data_freshness")

        if intent.reference_price is None:
            reject(
                "reference_price",
                "reference_price_missing",
                "An explicit reference price is required for risk calculation.",
            )
            notional_quote: Decimal | None = None
        else:
            notional_quote = intent.quantity * intent.reference_price
            pass_rule("reference_price")

        fx_rates = dict(context.fx_rates)

        def rate_for(currency: str) -> Decimal | None:
            if currency == context.portfolio.base_currency:
                return Decimal("1")
            return fx_rates.get(currency)

        notional_base: Decimal | None = None
        if notional_quote is not None:
            quote_rate = rate_for(intent.quote_currency)
            if quote_rate is None:
                reject(
                    "fx_conversion",
                    "quote_currency_fx_rate_missing",
                    f"No explicit {intent.quote_currency}-to-{context.portfolio.base_currency} rate is available.",
                )
            else:
                notional_base = notional_quote * quote_rate
                pass_rule("fx_conversion")
                if notional_base > self.config.max_order_notional_base:
                    reject(
                        "max_order_notional",
                        "max_order_notional_exceeded",
                        "The proposed order exceeds the configured base-currency notional limit.",
                    )
                else:
                    pass_rule("max_order_notional")

        equity = context.portfolio.equity
        if equity <= 0:
            reject(
                "positive_portfolio_equity",
                "portfolio_equity_not_positive",
                "Risk limits require positive portfolio equity.",
            )
        else:
            pass_rule("positive_portfolio_equity")

        position = next(
            (
                item for item in context.portfolio.positions
                if item.instrument_id == intent.proposal.instrument_id
            ),
            None,
        )

        if intent.proposal.side is Side.BUY:
            cash = next(
                (
                    item for item in context.portfolio.cash_balances
                    if item.currency == intent.quote_currency
                ),
                None,
            )
            if cash is None or notional_quote is None:
                reject(
                    "available_quote_cash",
                    "quote_currency_cash_missing",
                    f"No {intent.quote_currency} cash balance is available for this buy.",
                )
            else:
                estimated_fee = notional_quote * self.config.estimated_fee_bps / Decimal("10000")
                required_cash = notional_quote + estimated_fee
                if required_cash > cash.available_amount:
                    reject(
                        "available_quote_cash",
                        "insufficient_available_cash",
                        "The buy requires more quote-currency cash than is available after reservations.",
                    )
                else:
                    pass_rule("available_quote_cash")
        else:
            available_position = (
                position.available_quantity
                if position is not None and position.available_quantity is not None
                else position.quantity if position is not None else Decimal("0")
            )
            if position is None or intent.quantity > available_position:
                reject(
                    "owned_position_quantity",
                    "sell_exceeds_owned_position",
                    "The sell quantity exceeds the available, unlocked long position.",
                )
            else:
                pass_rule("owned_position_quantity")

        current_instrument_base = Decimal("0")
        current_instrument_rate = (
            rate_for(position.quote_currency) if position is not None else None
        )
        if position is not None:
            if current_instrument_rate is None:
                reject(
                    "position_fx_conversion",
                    "position_currency_fx_rate_missing",
                    f"No explicit FX rate is available for the existing {position.quote_currency} position.",
                )
            else:
                current_instrument_base = position.market_value * current_instrument_rate

        projected_instrument_base: Decimal | None = None
        projected_gross_exposure: Decimal | None = None
        if notional_base is not None and equity > 0:
            if intent.proposal.side is Side.BUY:
                projected_instrument_base = current_instrument_base + notional_base
                projected_gross_exposure = context.portfolio.gross_exposure + notional_base
            elif position is not None and position.quantity > 0:
                reduction = position.market_value * (
                    intent.quantity / position.quantity
                )
                reduction_rate = current_instrument_rate or Decimal("0")
                reduction_base = reduction * reduction_rate
                projected_instrument_base = max(
                    Decimal("0"), current_instrument_base - reduction_base
                )
                projected_gross_exposure = max(
                    Decimal("0"), context.portfolio.gross_exposure - reduction_base
                )

        if projected_instrument_base is not None and equity > 0:
            allocation = projected_instrument_base / equity
            if allocation > self.config.max_instrument_allocation_ratio:
                reject(
                    "max_instrument_allocation",
                    "max_instrument_allocation_exceeded",
                    "The proposed transaction would exceed the instrument allocation limit.",
                )
            else:
                pass_rule("max_instrument_allocation")

        asset_class_positions = [
            item
            for item in context.portfolio.positions
            if item.asset_class is intent.proposal.asset_class
        ]
        missing_asset_class_rates = sorted({
            item.quote_currency
            for item in asset_class_positions
            if rate_for(item.quote_currency) is None
        })
        projected_asset_class_base: Decimal | None = None
        if missing_asset_class_rates:
            reject(
                "asset_class_fx_conversion",
                "asset_class_fx_rate_missing",
                "Explicit valuation rates are missing for existing positions in this asset class: "
                + ", ".join(missing_asset_class_rates),
            )
        elif notional_base is not None and equity > 0:
            current_asset_class_base = sum(
                (
                    item.market_value * (rate_for(item.quote_currency) or Decimal("0"))
                    for item in asset_class_positions
                ),
                Decimal("0"),
            ) + dict(context.pending_asset_class_exposure_base).get(
                intent.proposal.asset_class, Decimal("0")
            )
            if intent.proposal.side is Side.BUY:
                projected_asset_class_base = current_asset_class_base + notional_base
            elif position is not None and position.quantity > 0:
                reduction = position.market_value * (
                    intent.quantity / position.quantity
                )
                reduction_rate = current_instrument_rate or Decimal("0")
                projected_asset_class_base = max(
                    Decimal("0"), current_asset_class_base - reduction * reduction_rate
                )

        if projected_asset_class_base is not None and equity > 0:
            asset_class_allocation = projected_asset_class_base / equity
            if asset_class_allocation > self.config.max_asset_class_allocation_ratio:
                reject(
                    "max_asset_class_allocation",
                    "max_asset_class_allocation_exceeded",
                    "The proposed transaction would exceed the asset-class allocation limit.",
                )
            else:
                pass_rule("max_asset_class_allocation")

        if projected_gross_exposure is not None and equity > 0:
            gross_ratio = projected_gross_exposure / equity
            if gross_ratio > self.config.max_gross_exposure_ratio:
                reject(
                    "max_gross_exposure",
                    "max_gross_exposure_exceeded",
                    "The proposed transaction would exceed the portfolio gross-exposure limit.",
                )
            else:
                pass_rule("max_gross_exposure")

        if context.session_start_equity > 0:
            daily_loss = max(
                Decimal("0"),
                (context.session_start_equity - equity) / context.session_start_equity,
            )
            if daily_loss >= self.config.max_daily_loss_ratio:
                reject(
                    "daily_loss_limit",
                    "daily_loss_limit_breached",
                    "The portfolio has reached its configured daily-loss limit.",
                )
            else:
                pass_rule("daily_loss_limit")

        if context.peak_equity > 0:
            drawdown = max(
                Decimal("0"),
                (context.peak_equity - equity) / context.peak_equity,
            )
            if drawdown >= self.config.max_drawdown_ratio:
                reject(
                    "maximum_drawdown",
                    "maximum_drawdown_breached",
                    "The portfolio has reached its configured drawdown limit.",
                )
            else:
                pass_rule("maximum_drawdown")

        future_orders = [
            timestamp for timestamp in context.recent_order_times
            if timestamp > context.now
        ]
        if future_orders:
            reject(
                "order_history_integrity",
                "future_order_timestamp",
                "Recent order history contains a timestamp in the future.",
            )
        recent = [
            timestamp for timestamp in context.recent_order_times
            if timedelta(0) <= context.now - timestamp < timedelta(hours=1)
        ]
        if len(recent) >= self.config.max_orders_per_hour:
            reject(
                "max_orders_per_hour",
                "max_order_frequency_exceeded",
                "The configured maximum number of orders per hour has been reached.",
            )
        else:
            pass_rule("max_orders_per_hour")
        if recent and self.config.cooldown_seconds:
            elapsed = (context.now - max(recent)).total_seconds()
            if elapsed < self.config.cooldown_seconds:
                reject(
                    "order_cooldown",
                    "order_cooldown_active",
                    "The configured order cooldown has not elapsed.",
                )
            else:
                pass_rule("order_cooldown")
        else:
            pass_rule("order_cooldown")

        unique_rules = tuple(dict.fromkeys(applied_rules))
        unique_rejections = tuple(dict.fromkeys(rejection_codes))
        explanation = (
            "All configured risk checks passed."
            if not unique_rejections
            else "Risk checks rejected this proposal: " + "; ".join(reasons)
        )
        return RiskDecision(
            decision_id=decision_id,
            intent_id=intent.intent_id,
            outcome=RiskOutcome.REJECTED if unique_rejections else RiskOutcome.APPROVED,
            evaluated_at=context.now,
            policy_version=self.config.version,
            applied_rules=unique_rules,
            rejection_codes=unique_rejections,
            explanation=explanation,
        )
