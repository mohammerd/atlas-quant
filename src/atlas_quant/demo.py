"""Research-only demonstration of the default-deny Shariah gate."""
from atlas_quant.compliance.policy import (
    ShariahPolicy, Side, TradeProposal, TransactionKind, evaluate_trade,
)
from atlas_quant.models import AssetClass

def run_demo() -> str:
    policy = ShariahPolicy()
    cases = [
        ("Unreviewed equity spot purchase",
         TradeProposal("EXAMPLE-EQUITY", AssetClass.EQUITY, Side.BUY, TransactionKind.SPOT, cash_funded=True), None),
        ("Leveraged FX position",
         TradeProposal("EUR/USD", AssetClass.FX, Side.BUY, TransactionKind.SPOT, cash_funded=False, leverage=True), None),
        ("Crypto perpetual contract",
         TradeProposal("BTC-PERP", AssetClass.CRYPTO, Side.BUY, TransactionKind.PERPETUAL, cash_funded=True), None),
    ]
    lines = [
        "PROJECT ATLAS — LOCAL DEMO",
        "Research and policy simulation only; no market orders or investment recommendations.",
        "Equities require instrument-specific review; FX and crypto are disabled by default.", "",
    ]
    for label, proposal, review in cases:
        decision = evaluate_trade(proposal, review, policy)
        status = "PASS" if decision.policy_checks_passed else "BLOCK"
        lines.extend([f"{label}: {status} [{decision.code}]", f"  {decision.explanation}"])
    lines.extend(["", "No transaction is authorized by this demonstration.",
                  "Qualified adviser review and production governance are required before future use."])
    return "\n".join(lines)
