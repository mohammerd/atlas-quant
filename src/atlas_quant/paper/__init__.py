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
]
