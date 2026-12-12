from atlas_quant.demo import run_demo

def test_demo_blocks_all_examples():
    output = run_demo()
    assert "BLOCK [missing_shariah_review]" in output
    assert "BLOCK [financing_not_permitted]" in output
    assert "BLOCK [prohibited_transaction_structure]" in output
    assert "no market orders" in output
