from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas_quant.data.dataset_manifest import DatasetManifest
from atlas_quant.data.spot_history_quality import evaluate_binance_spot_history
from atlas_quant.models import AssetClass, MarketBar, VolumeType


START = datetime(2026, 1, 1, tzinfo=UTC)


def make_bars(days: tuple[int, ...] = (0, 1, 2)) -> list[MarketBar]:
    result = []
    for day in days:
        price = Decimal("100") + Decimal(day)
        result.append(MarketBar(
            instrument_id="BTC/USDT",
            asset_class=AssetClass.CRYPTO,
            venue="BINANCE_SPOT",
            timestamp=START + timedelta(days=day),
            timeframe="1d",
            open=price,
            high=price + Decimal("1"),
            low=price - Decimal("1"),
            close=price,
            volume=Decimal("2.5"),
            volume_unit="BTC",
            currency="USDT",
            volume_type=VolumeType.TRADED,
            source="binance_spot_public_api",
            adjustment="unadjusted",
        ))
    return result


def make_manifest(
    *,
    end: datetime = START + timedelta(days=3),
    row_count: int = 3,
    provider: str = "Binance Spot public market-data API",
    data_rights_status: str = "unverified",
) -> DatasetManifest:
    bars = make_bars()
    return DatasetManifest(
        schema_version="atlas.dataset-manifest.v1",
        file_name="BTCUSDT-1d.csv",
        sha256="a" * 64,
        row_count=row_count,
        created_at="2026-01-04T00:00:00Z",
        retrieved_at="2026-01-04T00:10:00Z",
        provider=provider,
        endpoint="https://data-api.binance.vision/api/v3/klines",
        request_parameters={
            "symbol": "BTCUSDT",
            "interval": "1d",
            "start": START.isoformat(),
            "end_exclusive": end.isoformat(),
        },
        instrument_id="BTC/USDT",
        asset_class="crypto",
        venue="BINANCE_SPOT",
        timeframe="1d",
        currency="USDT",
        source="binance_spot_public_api",
        start_timestamp=bars[0].timestamp.isoformat().replace("+00:00", "Z"),
        end_timestamp=bars[-1].timestamp.isoformat().replace("+00:00", "Z"),
        adjustment_policy="unadjusted",
        corporate_action_coverage="not_applicable_crypto_spot",
        data_rights_status=data_rights_status,
    )


def test_complete_daily_history_passes_technical_gate_but_preserves_rights_warning():
    report = evaluate_binance_spot_history(
        make_bars(),
        make_manifest(),
        as_of=START + timedelta(days=5),
    )

    assert report.technically_complete is True
    assert report.blocking_reasons == ()
    assert report.expected_bar_count == 3
    assert report.actual_bar_count == 3
    assert report.missing_bar_count == 0
    assert report.unexpected_bar_count == 0
    assert report.last_bar_complete is True
    assert "data_rights_unverified" in report.warnings
    assert report.data_rights_status == "unverified"


def test_missing_daily_candle_blocks_with_exact_missing_timestamp():
    bars = make_bars(days=(0, 2))
    report = evaluate_binance_spot_history(
        bars,
        make_manifest(row_count=2),
        as_of=START + timedelta(days=5),
    )

    assert report.technically_complete is False
    assert "missing_candles" in report.blocking_reasons
    assert report.missing_bar_count == 1
    assert report.missing_timestamps_preview == ("2026-01-02T00:00:00Z",)


def test_candle_outside_requested_range_blocks():
    bars = make_bars(days=(0, 1, 3))
    report = evaluate_binance_spot_history(
        bars,
        make_manifest(row_count=3),
        as_of=START + timedelta(days=5),
    )

    assert report.technically_complete is False
    assert "unexpected_candles" in report.blocking_reasons
    assert report.unexpected_bar_count == 1
    assert report.unexpected_timestamps_preview == ("2026-01-04T00:00:00Z",)


def test_incomplete_latest_candle_blocks():
    report = evaluate_binance_spot_history(
        make_bars(),
        make_manifest(),
        as_of=START + timedelta(days=2, hours=12),
    )

    assert report.technically_complete is False
    assert "latest_candle_incomplete" in report.blocking_reasons
    assert report.last_bar_complete is False


def test_requested_end_in_future_blocks_even_when_returned_bars_are_complete():
    report = evaluate_binance_spot_history(
        make_bars(),
        make_manifest(),
        as_of=START + timedelta(days=2),
    )

    assert report.technically_complete is False
    assert "requested_end_is_in_the_future" in report.blocking_reasons


def test_non_binance_provider_is_rejected():
    report = evaluate_binance_spot_history(
        make_bars(),
        make_manifest(provider="other provider"),
        as_of=START + timedelta(days=5),
    )

    assert report.technically_complete is False
    assert "provider_not_binance_spot_history" in report.blocking_reasons


def test_manifest_interval_mismatch_blocks():
    manifest = replace(
        make_manifest(),
        request_parameters={
            "symbol": "BTCUSDT",
            "interval": "1h",
            "start": START.isoformat(),
            "end_exclusive": (START + timedelta(days=3)).isoformat(),
        },
    )
    report = evaluate_binance_spot_history(
        make_bars(),
        manifest,
        as_of=START + timedelta(days=5),
    )

    assert report.technically_complete is False
    assert "request_interval_mismatch" in report.blocking_reasons
    assert "manifest_timeframe_mismatch" not in report.blocking_reasons


def test_unsupported_calendar_interval_blocks_without_guessing_month_length():
    manifest = replace(
        make_manifest(),
        timeframe="1M",
        request_parameters={
            "symbol": "BTCUSDT",
            "interval": "1M",
            "start": START.isoformat(),
            "end_exclusive": (START + timedelta(days=90)).isoformat(),
        },
    )
    report = evaluate_binance_spot_history(
        make_bars(),
        manifest,
        as_of=START + timedelta(days=100),
    )

    assert report.technically_complete is False
    assert "unsupported_interval" in report.blocking_reasons


def test_mixed_series_and_canonical_validation_fail_closed():
    bars = make_bars()
    bars[1] = replace(bars[1], instrument_id="ETH/USDT")
    report = evaluate_binance_spot_history(
        bars,
        make_manifest(),
        as_of=START + timedelta(days=5),
    )

    assert report.technically_complete is False
    assert "mixed_market_data_series" in report.blocking_reasons
    assert "canonical_validation_failed" not in report.blocking_reasons
