from pathlib import Path
import pytest
from atlas_quant.data.csv_provider import read_bars
from atlas_quant.data.validation import validate_bars
from atlas_quant.data.reporting import build_market_report

ROOT = Path(__file__).resolve().parents[1]

def test_sample_csv_loads_and_validates():
    bars = read_bars(ROOT / "examples" / "sample_bars.csv")
    assert len(bars) == 6 and validate_bars(bars).is_valid
    assert bars[2].volume_type.value == "tick"
    report = build_market_report(bars)
    assert "EQUITY" in report and "FX" in report and "tick" in report

def test_naive_timestamp_rejected(tmp_path):
    source = tmp_path / "bad.csv"
    source.write_text(
        "instrument_id,asset_class,venue,timestamp,timeframe,open,high,low,close,volume,"
        "volume_unit,currency,volume_type,source,adjustment\n"
        "X,equity,V,2026-01-01,1d,1,2,0.5,1.5,10,shares,USD,traded,test,unadjusted\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="timezone"):
        read_bars(source)
