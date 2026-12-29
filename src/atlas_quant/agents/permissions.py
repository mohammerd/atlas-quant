"""Role-to-capability policy for Atlas's specialised agents."""

from __future__ import annotations

from atlas_quant.agents.contracts import AgentRole, Capability

# Public market-data reads are safe for every specialist. The capability is
# strictly read-only and does not expose exchange credentials or order tools.
ROLE_CAPABILITIES: dict[AgentRole, frozenset[Capability]] = {
    AgentRole.SCOUT: frozenset({
        Capability.MARKET_DATA_READ,
        Capability.DATASET_READ,
    }),
    AgentRole.QUANT: frozenset({
        Capability.MARKET_DATA_READ,
        Capability.DATASET_READ,
        Capability.RESEARCH_READ,
        Capability.RESEARCH_RUN,
    }),
    AgentRole.RESEARCH: frozenset({
        Capability.MARKET_DATA_READ,
        Capability.DATASET_READ,
        Capability.RESEARCH_READ,
        Capability.RESEARCH_RUN,
    }),
    AgentRole.TRADER: frozenset({
        Capability.MARKET_DATA_READ,
        Capability.DATASET_READ,
        Capability.RESEARCH_READ,
        Capability.PAPER_PORTFOLIO_READ,
        Capability.PAPER_SIMULATION_RUN,
        Capability.RISK_READ,
        Capability.POLICY_READ,
    }),
    AgentRole.PORTFOLIO: frozenset({
        Capability.MARKET_DATA_READ,
        Capability.RESEARCH_READ,
        Capability.PAPER_PORTFOLIO_READ,
    }),
    AgentRole.AUDIT: frozenset({
        Capability.MARKET_DATA_READ,
        Capability.AUDIT_READ,
        Capability.PAPER_PORTFOLIO_READ,
        Capability.RISK_READ,
        Capability.POLICY_READ,
    }),
}


def capabilities_for(role: AgentRole) -> frozenset[Capability]:
    """Return the immutable capabilities granted to one profile."""
    try:
        return ROLE_CAPABILITIES[role]
    except KeyError as exc:
        raise ValueError(f"unknown Atlas agent role: {role}") from exc
