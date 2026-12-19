"""Provider-neutral, capability-scoped Atlas research agents."""

from atlas_quant.agents.contracts import (
    AgentExecution,
    AgentPlan,
    AgentRequest,
    AgentRole,
    Capability,
    EvidenceRef,
    ToolCall,
    ToolEffect,
)
from atlas_quant.agents.profiles import AGENT_PROFILES, AgentProfile, get_agent_profile
from atlas_quant.agents.registry import ToolDefinition, ToolRegistry
from atlas_quant.agents.runtime import AgentProvider, AgentRuntime
from atlas_quant.agents.services import AgentToolServices, build_agent_tool_registry
from atlas_quant.agents.providers import (
    AgentProviderError,
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
)

__all__ = [
    "AGENT_PROFILES",
    "AgentExecution",
    "AgentPlan",
    "AgentProfile",
    "AgentProvider",
    "AgentRequest",
    "AgentRole",
    "AgentRuntime",
    "AgentToolServices",
    "AgentProviderError",
    "OpenAICompatibleConfig",
    "OpenAICompatibleProvider",
    "build_agent_tool_registry",
    "Capability",
    "EvidenceRef",
    "ToolCall",
    "ToolDefinition",
    "ToolEffect",
    "ToolRegistry",
    "get_agent_profile",
]
