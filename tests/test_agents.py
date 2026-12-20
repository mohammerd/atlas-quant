from __future__ import annotations

from collections.abc import Sequence

import pytest

from atlas_quant.agents.adapters.paper import register_paper_simulation_tool
from atlas_quant.agents.contracts import (
    AgentPlan,
    AgentRequest,
    AgentRole,
    Capability,
    ToolCall,
    ToolEffect,
)
from atlas_quant.agents.profiles import AgentProfile, get_agent_profile
from atlas_quant.agents.registry import ToolDefinition, ToolRegistry
from atlas_quant.agents.runtime import AgentExecutionCancelled, AgentRuntime


class StubProvider:
    def __init__(self, plan: AgentPlan) -> None:
        self.result = plan
        self.visible_tools: Sequence[dict[str, str]] = ()
        self.profile: AgentProfile | None = None

    def plan(
        self,
        *,
        profile: AgentProfile,
        request: AgentRequest,
        available_tools: Sequence[dict[str, str]],
    ) -> AgentPlan:
        self.profile = profile
        self.visible_tools = available_tools
        return self.result


def test_all_six_agent_profiles_are_registered() -> None:
    assert set(AgentRole) == set(get_agent_profile(role).role for role in AgentRole)
    assert len(AgentRole) == 6


def test_paper_simulation_tool_is_visible_only_to_trader() -> None:
    registry = ToolRegistry()
    register_paper_simulation_tool(
        registry,
        handler=lambda arguments: {"account": arguments["account_id"], "fills": 0},
    )

    trader_tools = registry.available_tools(get_agent_profile(AgentRole.TRADER))
    scout_tools = registry.available_tools(get_agent_profile(AgentRole.SCOUT))

    assert [tool["name"] for tool in trader_tools] == ["paper.simulation.run"]
    assert scout_tools == ()


def test_trader_can_request_paper_simulation_through_registered_handler() -> None:
    registry = ToolRegistry()
    register_paper_simulation_tool(
        registry,
        handler=lambda arguments: {"account": arguments["account_id"], "fills": 0},
    )
    provider = StubProvider(
        AgentPlan(
            summary="Run the requested historical simulation.",
            tool_calls=(ToolCall("paper.simulation.run", {"account_id": "paper-test-001"}),),
        )
    )
    runtime = AgentRuntime(provider=provider, tools=registry)

    result = runtime.execute(
        AgentRole.TRADER,
        AgentRequest(request_id="request-001", task="Simulate the approved strategy."),
    )

    assert result.agent is AgentRole.TRADER
    assert result.tool_results[0].effect is ToolEffect.PAPER_SIMULATION
    assert result.tool_results[0].output == {"account": "paper-test-001", "fills": 0}


def test_scout_cannot_invoke_paper_simulation_even_if_provider_requests_it() -> None:
    registry = ToolRegistry()
    register_paper_simulation_tool(registry, handler=lambda _: {"fills": 0})
    provider = StubProvider(
        AgentPlan(
            summary="Attempt a paper simulation.",
            tool_calls=(ToolCall("paper.simulation.run", {}),),
        )
    )
    runtime = AgentRuntime(provider=provider, tools=registry)

    with pytest.raises(PermissionError, match="lacks paper_simulation.run"):
        runtime.execute(
            AgentRole.SCOUT,
            AgentRequest(request_id="request-002", task="Run a simulation."),
        )


def test_unregistered_tools_cannot_be_called() -> None:
    registry = ToolRegistry()
    runtime = AgentRuntime(
        provider=StubProvider(
            AgentPlan(
                summary="Call an unregistered tool.",
                tool_calls=(ToolCall("exchange.place_order", {}),),
            )
        ),
        tools=registry,
    )

    with pytest.raises(LookupError, match="not registered"):
        runtime.execute(
            AgentRole.TRADER,
            AgentRequest(request_id="request-003", task="Try an unregistered action."),
        )


def test_live_execution_capability_does_not_exist() -> None:
    assert "live_order.execute" not in {capability.value for capability in Capability}
    assert "wallet.sign" not in {capability.value for capability in Capability}
    assert "funds.withdraw" not in {capability.value for capability in Capability}


def test_tool_effect_must_match_its_capability() -> None:
    with pytest.raises(ValueError, match="requires the paper_simulation"):
        ToolDefinition(
            name="paper.simulation.run",
            description="Wrongly declare paper simulation as read only.",
            capability=Capability.PAPER_SIMULATION_RUN,
            effect=ToolEffect.READ_ONLY,
            handler=lambda _: None,
        )


def test_agent_tool_calls_are_bounded() -> None:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="research.run",
            description="Start an approved reproducible research job.",
            capability=Capability.RESEARCH_RUN,
            effect=ToolEffect.RESEARCH_JOB,
            handler=lambda _: {"job": "test"},
        )
    )
    plan = AgentPlan(
        summary="Too many tool calls.",
        tool_calls=tuple(ToolCall("research.run", {}) for _ in range(3)),
    )
    runtime = AgentRuntime(provider=StubProvider(plan), tools=registry, max_tool_calls=2)

    with pytest.raises(ValueError, match="tool-call limit"):
        runtime.execute(
            AgentRole.RESEARCH,
            AgentRequest(request_id="request-004", task="Start research."),
        )


def test_quant_cannot_access_audit_or_portfolio_tools() -> None:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="audit.read",
            description="Read immutable audit records.",
            capability=Capability.AUDIT_READ,
            effect=ToolEffect.READ_ONLY,
            handler=lambda _: [],
        )
    )
    provider = StubProvider(AgentPlan(summary="Inspect audit records."))
    result = AgentRuntime(provider=provider, tools=registry).execute(
        AgentRole.QUANT,
        AgentRequest(request_id="request-005", task="Inspect audit history."),
    )

    assert result.tool_results == ()
    assert provider.visible_tools == ()


def test_duplicate_tool_registration_is_rejected() -> None:
    registry = ToolRegistry()
    tool = ToolDefinition(
        name="market.data.read",
        description="Read approved public market data.",
        capability=Capability.MARKET_DATA_READ,
        effect=ToolEffect.READ_ONLY,
        handler=lambda _: [],
    )
    registry.register(tool)

    with pytest.raises(ValueError, match="already registered"):
        registry.register(tool)



class SequenceProvider:
    def __init__(self, plans: list[AgentPlan]) -> None:
        self.plans = list(plans)
        self.requests: list[AgentRequest] = []

    def plan(
        self,
        *,
        profile: AgentProfile,
        request: AgentRequest,
        available_tools: Sequence[dict[str, str]],
    ) -> AgentPlan:
        self.requests.append(request)
        if not self.plans:
            raise AssertionError("provider received more planning steps than expected")
        return self.plans.pop(0)


def test_runtime_performs_a_followup_reasoning_step_with_tool_results():
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="market.data.summary",
            description="Read a registered market dataset.",
            capability=Capability.MARKET_DATA_READ,
            effect=ToolEffect.READ_ONLY,
            handler=lambda _: {"instrument_id": "BTCUSDT", "close": "100"},
        )
    )
    provider = SequenceProvider([
        AgentPlan(
            summary="I will inspect the market data.",
            tool_calls=(ToolCall("market.data.summary", {"dataset_id": "btc"}),),
            continue_after_tools=True,
        ),
        AgentPlan(summary="The latest validated close is 100 USDT."),
    ])

    result = AgentRuntime(provider=provider, tools=registry).execute(
        AgentRole.SCOUT,
        AgentRequest(request_id="request-loop", task="Inspect BTC spot data."),
    )

    assert len(provider.requests) == 2
    assert provider.requests[1].context["previous_tool_results"][0]["output"]["close"] == "100"
    assert result.summary == "The latest validated close is 100 USDT."
    assert len(result.tool_results) == 1


def test_runtime_preflights_all_calls_before_invoking_any_handler():
    registry = ToolRegistry()
    calls: list[str] = []
    registry.register(
        ToolDefinition(
            name="dataset.inspect",
            description="Inspect a registered dataset.",
            capability=Capability.DATASET_READ,
            effect=ToolEffect.READ_ONLY,
            handler=lambda _: calls.append("read"),
        )
    )
    provider = StubProvider(
        AgentPlan(
            summary="Attempt a permitted and an unregistered call.",
            tool_calls=(
                ToolCall("dataset.inspect", {"dataset_id": "btc"}),
                ToolCall("exchange.place_order", {}),
            ),
        )
    )

    with pytest.raises(LookupError, match="not registered"):
        AgentRuntime(provider=provider, tools=registry).execute(
            AgentRole.SCOUT,
            AgentRequest(request_id="request-preflight", task="Inspect BTC."),
        )
    assert calls == []


def test_runtime_allows_at_most_one_state_changing_tool_per_request():
    registry = ToolRegistry()
    invocation_count = 0

    def start_research(_: object) -> dict[str, str]:
        nonlocal invocation_count
        invocation_count += 1
        return {"job_id": "job-001"}

    registry.register(
        ToolDefinition(
            name="research.run",
            description="Start one approved research run.",
            capability=Capability.RESEARCH_RUN,
            effect=ToolEffect.RESEARCH_JOB,
            handler=start_research,
        )
    )
    provider = SequenceProvider([
        AgentPlan(
            summary="Start one research run.",
            tool_calls=(ToolCall("research.run", {}),),
            continue_after_tools=True,
        ),
        AgentPlan(
            summary="Try to start another research run.",
            tool_calls=(ToolCall("research.run", {}),),
        ),
    ])

    with pytest.raises(PermissionError, match="at most one"):
        AgentRuntime(provider=provider, tools=registry).execute(
            AgentRole.RESEARCH,
            AgentRequest(request_id="request-one-side-effect", task="Run an experiment."),
        )
    assert invocation_count == 1



def test_cooperative_cancellation_prevents_tool_invocation():
    registry = ToolRegistry()
    invocations: list[str] = []
    registry.register(
        ToolDefinition(
            name="dataset.inspect",
            description="Inspect a registered dataset.",
            capability=Capability.DATASET_READ,
            effect=ToolEffect.READ_ONLY,
            handler=lambda _: invocations.append("called"),
        )
    )
    provider = StubProvider(
        AgentPlan(
            summary="Inspect the dataset.",
            tool_calls=(ToolCall("dataset.inspect", {"dataset_id": "btc"}),),
        )
    )

    with pytest.raises(AgentExecutionCancelled):
        AgentRuntime(provider=provider, tools=registry).execute(
            AgentRole.SCOUT,
            AgentRequest(request_id="request-cancel", task="Inspect the registered dataset."),
            should_cancel=lambda: True,
        )
    assert invocations == []
