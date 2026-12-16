from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas_quant.compliance.policy import ReviewStatus, ShariahReview
from atlas_quant.models import AssetClass, MarketBar, VolumeType
from atlas_quant.paper.ledger import PaperLedger
from atlas_quant.paper.portfolio_runner import (
    MultiMarketPaperSimulationConfig,
    run_multi_market_paper,
)
from atlas_quant.paper.risk import RiskConfig
from atlas_quant.research.strategies import BuyAndHold

START = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def make_bars(
    instrument_id: str,
    *,
    asset_class: AssetClass = AssetClass.EQUITY,
    currency: str = "USD",
    prices: tuple[str, ...] = ("100", "100", "102"),
):
    result = []
    for index, raw_price in enumerate(prices):
        price = Decimal(raw_price)
        result.append(
            MarketBar(
                instrument_id=instrument_id,
                asset_class=asset_class,
                venue="test-venue",
                timestamp=START + timedelta(days=index),
                timeframe="1d",
                open=price,
                high=price + Decimal("1"),
                low=price - Decimal("1"),
                close=price,
                volume=Decimal("1000"),
                volume_unit="shares" if asset_class is AssetClass.EQUITY else "base",
                currency=currency,
                volume_type=VolumeType.TRADED,
                source="test-fixture",
                adjustment="unadjusted",
            )
        )
    return tuple(result)


def make_review(instrument_id: str) -> ShariahReview:
    return ShariahReview(
        instrument_id=instrument_id,
        status=ReviewStatus.APPROVED,
        reviewer="TEST FIXTURE ONLY",
        methodology="test fixture",
        decision_reference="TEST-ONLY-NOT-ADVISER-APPROVAL",
        reviewed_at=START - timedelta(days=1),
        expires_at=START + timedelta(days=30),
        transaction_scope="spot",
    )


def make_risk(
    *,
    max_instrument_allocation_ratio: str = "0.25",
    max_gross_exposure_ratio: str = "0.90",
    max_order_notional_base: str = "10000",
    estimated_fee_bps: str = "20",
    max_asset_class_allocation_ratio: str = "1.00",
    max_market_data_age_seconds: int = 172800,
) -> RiskConfig:
    return RiskConfig(
        max_order_notional_base=Decimal(max_order_notional_base),
        max_instrument_allocation_ratio=Decimal(max_instrument_allocation_ratio),
        max_asset_class_allocation_ratio=Decimal(max_asset_class_allocation_ratio),
        max_gross_exposure_ratio=Decimal(max_gross_exposure_ratio),
        max_daily_loss_ratio=Decimal("0.50"),
        max_drawdown_ratio=Decimal("0.80"),
        estimated_fee_bps=Decimal(estimated_fee_bps),
        max_orders_per_hour=20,
        cooldown_seconds=0,
        max_market_data_age_seconds=max_market_data_age_seconds,
    )


def test_multi_market_runner_shares_one_account_across_quote_currencies(tmp_path):
    ledger = PaperLedger(tmp_path / "multi-market.sqlite3")
    bars = {
        "AAPL": make_bars("AAPL", currency="USD"),
        "ETH/USDT": make_bars(
            "ETH/USDT", asset_class=AssetClass.CRYPTO, currency="USDT",
            prices=("2000", "2000", "2040"),
        ),
    }
    strategies = {key: BuyAndHold() for key in bars}
    config = MultiMarketPaperSimulationConfig(
        initial_cash_by_currency={
            "USD": Decimal("15000"),
            "USDT": Decimal("15000"),
        },
        base_currency="USD",
        risk_config=make_risk(),
    )

    result = run_multi_market_paper(
        bars,
        strategies,
        ledger,
        account_id="multi-market-demo",
        config=config,
        fx_rates={"USDT": Decimal("1")},
        reviews={"AAPL": make_review("AAPL")},
    )

    assert result.audit_chain_verified is True
    assert result.filled_order_count >= 2
    assert {fill.instrument_id for fill in result.fills} == {"AAPL", "ETH/USDT"}
    positions = {position.instrument_id: position for position in ledger.get_positions("multi-market-demo")}
    assert set(positions) == {"AAPL", "ETH/USDT"}
    assert positions["AAPL"].quote_currency == "USD"
    assert positions["ETH/USDT"].quote_currency == "USDT"
    balances = {balance.currency: balance for balance in ledger.get_cash_balances("multi-market-demo")}
    assert balances["USD"].reserved_amount == Decimal("0")
    assert balances["USDT"].reserved_amount == Decimal("0")
    assert result.snapshots[-1].base_currency == "USD"


def test_buy_reservations_prevent_two_strategies_claiming_the_same_cash(tmp_path):
    ledger = PaperLedger(tmp_path / "reserved-cash.sqlite3")
    bars = {
        "AAA": make_bars("AAA"),
        "BBB": make_bars("BBB"),
    }
    reviews = {"AAA": make_review("AAA"), "BBB": make_review("BBB")}
    config = MultiMarketPaperSimulationConfig(
        initial_cash_by_currency={"USD": Decimal("5000")},
        base_currency="USD",
        risk_config=make_risk(
            max_instrument_allocation_ratio="0.50",
            max_gross_exposure_ratio="1.00",
        ),
    )

    result = run_multi_market_paper(
        bars,
        {key: BuyAndHold() for key in bars},
        ledger,
        account_id="reserved-cash-demo",
        config=config,
        reviews=reviews,
    )

    assert result.accepted_order_count >= 1
    assert result.rejected_order_count >= 1
    assert ledger.verify_audit_chain("reserved-cash-demo")
    balance = ledger.get_cash_balances("reserved-cash-demo")[0]
    assert balance.currency == "USD"
    assert balance.reserved_amount == Decimal("0")


def test_multi_market_runner_requires_explicit_valuation_rates(tmp_path):
    ledger = PaperLedger(tmp_path / "missing-rate.sqlite3")
    bars = {
        "ETH/USDT": make_bars(
            "ETH/USDT", asset_class=AssetClass.CRYPTO, currency="USDT"
        )
    }
    config = MultiMarketPaperSimulationConfig(
        initial_cash_by_currency={
            "USD": Decimal("1000"),
            "USDT": Decimal("1000"),
        },
        base_currency="USD",
        risk_config=make_risk(),
    )

    with pytest.raises(ValueError, match="explicit USDT-to-USD valuation rate"):
        run_multi_market_paper(
            bars,
            {"ETH/USDT": BuyAndHold()},
            ledger,
            account_id="missing-fx-demo",
            config=config,
        )


def test_multi_market_runner_does_not_enable_fx_instruments(tmp_path):
    ledger = PaperLedger(tmp_path / "fx-blocked.sqlite3")
    bars = {
        "EUR/USD": make_bars(
            "EUR/USD", asset_class=AssetClass.FX, currency="USD"
        )
    }
    config = MultiMarketPaperSimulationConfig(
        initial_cash_by_currency={"USD": Decimal("1000")},
        base_currency="USD",
        risk_config=make_risk(),
    )

    with pytest.raises(ValueError, match="FX instruments are not supported"):
        run_multi_market_paper(
            bars,
            {"EUR/USD": BuyAndHold()},
            ledger,
            account_id="fx-not-enabled",
            config=config,
        )


def test_multi_market_runner_requires_a_strategy_for_each_instrument(tmp_path):
    ledger = PaperLedger(tmp_path / "strategy-map.sqlite3")
    bars = {"AAA": make_bars("AAA"), "BBB": make_bars("BBB")}
    config = MultiMarketPaperSimulationConfig(
        initial_cash_by_currency={"USD": Decimal("1000")},
        base_currency="USD",
        risk_config=make_risk(),
    )

    with pytest.raises(ValueError, match="exactly one strategy"):
        run_multi_market_paper(
            bars,
            {"AAA": BuyAndHold()},
            ledger,
            account_id="missing-strategy",
            config=config,
        )



def test_asset_class_concentration_includes_other_same_timestamp_orders(tmp_path):
    ledger = PaperLedger(tmp_path / "asset-class-limit.sqlite3")
    bars = {
        "AAA": make_bars("AAA"),
        "BBB": make_bars("BBB"),
    }
    config = MultiMarketPaperSimulationConfig(
        initial_cash_by_currency={"USD": Decimal("10000")},
        base_currency="USD",
        risk_config=make_risk(
            max_instrument_allocation_ratio="0.90",
            max_asset_class_allocation_ratio="0.30",
            max_gross_exposure_ratio="1.00",
        ),
    )

    result = run_multi_market_paper(
        bars,
        {key: BuyAndHold() for key in bars},
        ledger,
        account_id="asset-class-limit",
        config=config,
        reviews={"AAA": make_review("AAA"), "BBB": make_review("BBB")},
    )

    assert result.filled_order_count == 1
    assert result.rejected_order_count == 1
    assert any(
        "max_asset_class_allocation_exceeded" in decision.risk_decision.rejection_codes
        for decision in result.pretrade_decisions
    )


def test_stale_existing_position_blocks_new_market_orders(tmp_path):
    ledger = PaperLedger(tmp_path / "stale-mark.sqlite3")
    early = make_bars("AAA")
    late_start = START + timedelta(days=5)
    late = tuple(
        MarketBar(
            instrument_id="BBB",
            asset_class=AssetClass.EQUITY,
            venue="test-venue",
            timestamp=late_start + timedelta(days=index),
            timeframe="1d",
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
            volume=Decimal("1000"),
            volume_unit="shares",
            currency="USD",
            volume_type=VolumeType.TRADED,
            source="test-fixture",
            adjustment="unadjusted",
        )
        for index in range(3)
    )
    config = MultiMarketPaperSimulationConfig(
        initial_cash_by_currency={"USD": Decimal("10000")},
        base_currency="USD",
        risk_config=make_risk(max_market_data_age_seconds=3600),
    )

    result = run_multi_market_paper(
        {"AAA": early, "BBB": late},
        {"AAA": BuyAndHold(), "BBB": BuyAndHold()},
        ledger,
        account_id="stale-mark-block",
        config=config,
        reviews={"AAA": make_review("AAA"), "BBB": make_review("BBB")},
    )

    assert any(fill.instrument_id == "AAA" for fill in result.fills)
    assert not any(fill.instrument_id == "BBB" for fill in result.fills)
    assert any(
        "market_data_stale" in decision.risk_decision.rejection_codes
        for decision in result.pretrade_decisions
    )



def test_price_gap_cancels_order_and_releases_reserved_cash(tmp_path):
    ledger = PaperLedger(tmp_path / "price-gap.sqlite3")
    bars = make_bars("GAP", prices=("100", "120", "121"))
    config = MultiMarketPaperSimulationConfig(
        initial_cash_by_currency={"USD": Decimal("10000")},
        base_currency="USD",
        risk_config=make_risk(),
    )

    result = run_multi_market_paper(
        {"GAP": bars},
        {"GAP": BuyAndHold()},
        ledger,
        account_id="price-gap",
        config=config,
        reviews={"GAP": make_review("GAP")},
    )

    assert result.filled_order_count == 0
    assert result.cancelled_order_count == 1
    assert result.fills == ()
    balance = ledger.get_cash_balances("price-gap")[0]
    assert balance.settled_amount == Decimal("10000")
    assert balance.reserved_amount == Decimal("0")
    assert result.audit_chain_verified
