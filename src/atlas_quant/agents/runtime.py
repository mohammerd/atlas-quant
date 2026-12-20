"""Bounded, multi-step orchestration for provider-generated Atlas plans."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

from atlas_quant.agents.contracts import (
    AgentExecution,
    AgentPlan,
    AgentRequest,
    AgentRole,
    AgentToolResult,
    EvidenceRef,
    ToolEffect,
)
from atlas_quant.agents.profiles import AgentProfile, get_agent_profile
from atlas_quant.agents.registry import ToolRegistry


class AgentExecutionCancelled(RuntimeError):
    """Raised when a durable job receives a cooperative cancellation request."""


class AgentProvider(Protocol):
    """Provider interface. Implementations return structured plans, never execute tools."""

    def plan(
        self,
        *,
        profile: AgentProfile,
        request: AgentRequest,
        available_tools: Sequence[dict[str, str]],
    ) -> AgentPlan:
        """Return one plan step; set continue_after_tools to request another step."""


class AgentRuntime:
    """Executes bounded plans using only role-authorised, host-registered tools."""

    def __init__(
        self,
        *,
        provider: AgentProvider,
        tools: ToolRegistry,
        max_tool_calls: int = 6,
        max_steps: int = 4,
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
        if (
            not isinstance(max_steps, int)
            or isinstance(max_steps, bool)
            or not 1 <= max_steps <= 8
        ):
            raise ValueError("max_steps must be between 1 and 8")
        self._provider = provider
        self._tools = tools
        self._max_tool_calls = max_tool_calls
        self._max_steps = max_steps

    def execute(
        self,
        role: AgentRole | str,
        request: AgentRequest,
        *,
        should_cancel: Callable[[], bool] | None = None,
    ) -> AgentExecution:
        """Run a bounded tool loop and return the final provider summary and evidence."""
        if not isinstance(request, AgentRequest):
            raise TypeError("request must be an AgentRequest")
        profile = get_agent_profile(role)
        visible_tools = self._tools.available_tools(profile)
        current_request = request
        all_results: list[AgentToolResult] = []
        all_evidence: list[EvidenceRef] = []
        side_effect_count = 0
        final_summary = ""

        for step in range(self._max_steps):
            if should_cancel is not None and should_cancel():
                raise AgentExecutionCancelled("agent job cancellation requested")
            plan = self._provider.plan(
                profile=profile,
                request=current_request,
                available_tools=visible_tools,
            )
            if not isinstance(plan, AgentPlan):
                raise TypeError("agent provider must return an AgentPlan")
            final_summary = plan.summary
            all_evidence.extend(plan.evidence)

            if plan.continue_after_tools and step == self._max_steps - 1:
                raise ValueError("agent exceeded the configured planning-step limit")
            if len(all_results) + len(plan.tool_calls) > self._max_tool_calls:
                raise ValueError("agent plan exceeds the configured total tool-call limit")

            # Preflight every call before invoking any handler. A malformed later
            # call must not leave an earlier state-changing tool half-executed.
            definitions = [
                self._tools.resolve(profile, call)
                for call in plan.tool_calls
            ]
            step_effects = sum(
                definition.effect is not ToolEffect.READ_ONLY
                for definition in definitions
            )
            side_effect_count += step_effects
            if side_effect_count > 1:
                raise PermissionError(
                    "an agent request may perform at most one research or paper side effect"
                )

            step_results: list[AgentToolResult] = []
            for call in plan.tool_calls:
                if should_cancel is not None and should_cancel():
                    raise AgentExecutionCancelled("agent job cancellation requested")
                step_results.append(self._tools.invoke(profile, call))
            all_results.extend(step_results)

            if not plan.continue_after_tools:
                break

            current_request = AgentRequest(
                request_id=request.request_id,
                task=request.task,
                context={
                    **dict(request.context),
                    "previous_tool_results": [
                        {
                            "tool_name": item.tool_name,
                            "effect": item.effect.value,
                            "output": item.output,
                        }
                        for item in all_results
                    ],
                },
            )

        return AgentExecution(
            request_id=request.request_id,
            agent=profile.role,
            summary=final_summary,
            tool_results=tuple(all_results),
            evidence=tuple(all_evidence),
        )
