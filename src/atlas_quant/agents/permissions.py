"""Role-to-capability policy for Atlas's specialised agents."""

from __future__ import annotations

from atlas_quant.agents.contracts import AgentRole, Capability

ROLE_CAPABILITIES: dict[AgentRole, frozenset[Capability]] = {
    AgentRole.SCOUT: frozenset({
        Capability.MARKET_DATA_READ,
        Capability.DATASET_READ,
    }),
    AgentRole.QUANT: frozenset({
        Capability.DATASET_READ,
        Capability.RESEARCH_READ,
        Capability.RESEARCH_RUN,
    }),
    AgentRole.RESEARCH: frozenset({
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
        Capability.RESEARCH_READ,
        Capability.PAPER_PORTFOLIO_READ,
    }),
    AgentRole.AUDIT: frozenset({
        Capability.AUDIT_READ,
        Capability.PAPER_PORTFOLIO_READ,
        Capability.RISK_READ,
        Capability.POLICY_READ,
    }),
}


def capabilities_for(role: AgentRole) -> frozenset[Capability]:
    """Return the immutable capabilities granted to one agent role."""
    try:
        return ROLE_CAPABILITIES[role]
    except KeyError as exc:
        raise ValueError(f"unknown Atlas agent role: {role}") from exc
