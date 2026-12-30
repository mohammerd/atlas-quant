"""Provider selection for Atlas agent runtimes."""

from __future__ import annotations

import os

from atlas_quant.agents.providers.openai_compatible import (
    AgentProviderError,
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
)
from atlas_quant.agents.providers.tinker_sampling import (
    TinkerSamplingConfig,
    TinkerSamplingProvider,
)


def build_agent_provider_from_environment():
    """Build the explicitly selected provider from server-side environment."""
    selected = os.environ.get("ATLAS_AGENT_PROVIDER", "openai_compatible").strip().lower()
    if selected == "tinker":
        return TinkerSamplingProvider(TinkerSamplingConfig.from_environment())
    if selected == "openai_compatible":
        return OpenAICompatibleProvider(OpenAICompatibleConfig.from_environment())
    raise ValueError(
        "ATLAS_AGENT_PROVIDER must be either 'openai_compatible' or 'tinker'"
    )


__all__ = [
    "AgentProviderError",
    "OpenAICompatibleConfig",
    "OpenAICompatibleProvider",
    "TinkerSamplingConfig",
    "TinkerSamplingProvider",
    "build_agent_provider_from_environment",
]
