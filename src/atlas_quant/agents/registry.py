"""Strict allowlist for tools that agents may invoke."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from atlas_quant.agents.contracts import (
    AgentRole,
    AgentToolResult,
    Capability,
    ToolCall,
    ToolEffect,
)
from atlas_quant.agents.profiles import AgentProfile

ToolHandler = Callable[[Mapping[str, object]], object]
_TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{1,99}$")


class ToolDefinition:
    """One explicitly registered host function with a declared effect."""

    def __init__(
        self,
        *,
        name: str,
        description: str,
        capability: Capability,
        effect: ToolEffect,
        handler: ToolHandler,
    ) -> None:
        if not isinstance(name, str) or not _TOOL_NAME_PATTERN.fullmatch(name):
            raise ValueError("tool name must be a lowercase dotted identifier")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("tool description must not be empty")
        if not isinstance(capability, Capability):
            raise TypeError("capability must be a Capability")
        if not isinstance(effect, ToolEffect):
            raise TypeError("effect must be a ToolEffect")
        if not callable(handler):
            raise TypeError("handler must be callable")
        expected_effect = {
            Capability.RESEARCH_RUN: ToolEffect.RESEARCH_JOB,
            Capability.PAPER_SIMULATION_RUN: ToolEffect.PAPER_SIMULATION,
        }.get(capability, ToolEffect.READ_ONLY)
        if effect is not expected_effect:
            raise ValueError(
                f"{capability.value} requires the {expected_effect.value} tool effect"
            )
        self.name = name
        self.description = description.strip()
        self.capability = capability
        self.effect = effect
        self.handler = handler


class ToolRegistry:
    """Runtime allowlist. Nothing is exposed to an agent unless registered."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}

    def register(self, definition: ToolDefinition) -> None:
        if not isinstance(definition, ToolDefinition):
            raise TypeError("definition must be a ToolDefinition")
        if definition.name in self._tools:
            raise ValueError(f"tool is already registered: {definition.name}")
        self._tools[definition.name] = definition

    def available_tools(self, profile: AgentProfile) -> tuple[dict[str, str], ...]:
        """Return tool descriptions visible to one profile, never handlers."""
        return tuple(
            {
                "name": item.name,
                "description": item.description,
                "capability": item.capability.value,
                "effect": item.effect.value,
            }
            for item in sorted(self._tools.values(), key=lambda tool: tool.name)
            if item.capability in profile.capabilities
        )

    def resolve(self, profile: AgentProfile, call: ToolCall) -> ToolDefinition:
        """Validate a tool request without invoking its handler."""
        definition = self._tools.get(call.name)
        if definition is None:
            raise LookupError(f"tool is not registered: {call.name}")
        if definition.capability not in profile.capabilities:
            raise PermissionError(
                f"agent role {profile.role.value} lacks {definition.capability.value}"
            )
        if (
            definition.effect is ToolEffect.PAPER_SIMULATION
            and profile.role is not AgentRole.TRADER
        ):
            raise PermissionError("only the Trader agent may request paper simulations")
        return definition

    def invoke(self, profile: AgentProfile, call: ToolCall) -> AgentToolResult:
        """Invoke a tool only after role, capability and effect checks pass."""
        definition = self.resolve(profile, call)
        output = definition.handler(call.arguments)
        return AgentToolResult(
            tool_name=definition.name,
            effect=definition.effect,
            output=output,
        )
