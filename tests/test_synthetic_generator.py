from scripts.generate_synthetic_dataset import generate_bars
from atlas_quant.data.validation import validate_bars


def test_synthetic_generator_is_deterministic_and_labelled():
    first = generate_bars(60, seed=17)
    second = generate_bars(60, seed=17)

    assert first == second
    assert validate_bars(first).is_valid
    assert all(bar.source == "synthetic_simulation_not_market_data" for bar in first)
    assert all(bar.venue == "SYNTHETIC_SIMULATOR" for bar in first)
