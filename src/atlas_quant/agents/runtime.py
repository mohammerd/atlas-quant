"""Bounded orchestration runtime for provider-generated Atlas agent plans."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from atlas_quant.agents.contracts import (
    AgentExecution,
    AgentPlan,
    AgentRequest,
    AgentRole,
)
from atlas_quant.agents.profiles import AgentProfile, get_agent_profile
from atlas_quant.agents.registry import ToolRegistry


class AgentProvider(Protocol):
    """Provider interface. Implementations must return structured plans, not run tools."""

    def plan(
        self,
        *,
        profile: AgentProfile,
        request: AgentRequest,
        available_tools: Sequence[dict[str, str]],
    ) -> AgentPlan:
        """Return a proposed plan; the runtime separately validates and executes it."""


class AgentRuntime:
    """Executes bounded plans from an injected model provider and allowlisted tools."""

    def __init__(
        self,
        *,
        provider: AgentProvider,
        tools: ToolRegistry,
        max_tool_calls: int = 6,
    ) -> None:
        if not callable(getattr(provider, "plan", None)):
            raise TypeError("provider must implement plan(profile, request, available_tools)")
        if not isinstance(tools, ToolRegistry):
            raise TypeError("tools must be a ToolRegistry")
        if (
            not isinstance(max_tool_calls, int)
            or isinstance(max_tool_calls, bool)
            or not 1 <= max_tool_calls <= 16
        ):
            raise ValueError("max_tool_calls must be between 1 and 16")
        self._provider = provider
        self._tools = tools
        self._max_tool_calls = max_tool_calls

    def execute(self, role: AgentRole | str, request: AgentRequest) -> AgentExecution:
        """Plan and execute one bounded request under the selected agent profile."""
        if not isinstance(request, AgentRequest):
            raise TypeError("request must be an AgentRequest")
        profile = get_agent_profile(role)
        visible_tools = self._tools.available_tools(profile)
        plan = self._provider.plan(
            profile=profile,
            request=request,
            available_tools=visible_tools,
        )
        if not isinstance(plan, AgentPlan):
            raise TypeError("agent provider must return an AgentPlan")
        if len(plan.tool_calls) > self._max_tool_calls:
            raise ValueError("agent plan exceeds the configured tool-call limit")

        results = tuple(self._tools.invoke(profile, call) for call in plan.tool_calls)
        return AgentExecution(
            request_id=request.request_id,
            agent=profile.role,
            summary=plan.summary,
            tool_results=results,
            evidence=plan.evidence,
        )
