"""Explicit registration point for the existing deterministic paper simulator."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from atlas_quant.agents.contracts import Capability, ToolEffect
from atlas_quant.agents.registry import ToolDefinition, ToolRegistry

PaperSimulationHandler = Callable[[Mapping[str, object]], object]


def register_paper_simulation_tool(
    registry: ToolRegistry,
    *,
    handler: PaperSimulationHandler,
) -> None:
    """Expose one host-owned paper-simulation service to the Trader role.

    The host handler must resolve caller-authorised dataset/account identifiers,
    create or select a fresh paper account, supply genuine policy evidence, and
    call Atlas's existing run_paper_strategy or run_multi_market_paper engine.
    It must not write ledger rows directly or call a broker/private exchange API.
    """
    if not isinstance(registry, ToolRegistry):
        raise TypeError("registry must be a ToolRegistry")
    if not callable(handler):
        raise TypeError("handler must be callable")

    registry.register(
        ToolDefinition(
            name="paper.simulation.run",
            description=(
                "Run a deterministic historical paper simulation through Atlas's "
                "existing Shariah and risk gates. Never places a live order."
            ),
            capability=Capability.PAPER_SIMULATION_RUN,
            effect=ToolEffect.PAPER_SIMULATION,
            handler=handler,
        )
    )
