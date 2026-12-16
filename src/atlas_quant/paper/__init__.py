"""Paper-trading domain contracts.

These types describe proposed actions and simulated portfolio records only.
They do not provide broker connectivity or live order execution.
"""

from atlas_quant.paper.contracts import (
    AuditEvent,
    CashBalance,
    OrderIntent,
    PaperFill,
    PaperOrder,
    PaperOrderStatus,
    PortfolioSnapshot,
    Position,
    RiskDecision,
    RiskOutcome,
)
from atlas_quant.paper.pretrade import PreTradeDecision, evaluate_pretrade
from atlas_quant.paper.risk import MarketDataStatus, RiskConfig, RiskContext, RiskEngine
from atlas_quant.paper.portfolio_runner import (
    InstrumentTargetObservation,
    MultiMarketPaperSimulationConfig,
    MultiMarketPaperSimulationResult,
    run_multi_market_paper,
)
from atlas_quant.paper.settlement import (
    CurrencyAmount,
    FXExchangeProposal,
    FXSettlementEvidence,
    SettlementEvidenceClass,
    SettlementLegDirection,
    SettlementLegEvidence,
    SettlementLegStatus,
    SettlementValidation,
)

__all__ = [
    "AuditEvent",
    "CashBalance",
    "OrderIntent",
    "PaperFill",
    "PaperOrder",
    "PaperOrderStatus",
    "PortfolioSnapshot",
    "Position",
    "RiskDecision",
    "RiskOutcome",
    "PreTradeDecision",
    "evaluate_pretrade",
    "MarketDataStatus",
    "RiskConfig",
    "RiskContext",
    "RiskEngine",
    "CurrencyAmount",
    "FXExchangeProposal",
    "FXSettlementEvidence",
    "SettlementEvidenceClass",
    "SettlementLegDirection",
    "SettlementLegEvidence",
    "SettlementLegStatus",
    "SettlementValidation",
    "MultiMarketPaperSimulationConfig",
    "MultiMarketPaperSimulationResult",
    "InstrumentTargetObservation",
    "run_multi_market_paper",
]
