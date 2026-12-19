"""Validated contracts shared by Atlas agents and their tool runtime."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class AgentRole(StrEnum):
    SCOUT = "scout"
    QUANT = "quant"
    RESEARCH = "research"
    TRADER = "trader"
    PORTFOLIO = "portfolio"
    AUDIT = "audit"


class Capability(StrEnum):
    MARKET_DATA_READ = "market_data.read"
    DATASET_READ = "dataset.read"
    RESEARCH_READ = "research.read"
    RESEARCH_RUN = "research.run"
    PAPER_PORTFOLIO_READ = "paper_portfolio.read"
    PAPER_SIMULATION_RUN = "paper_simulation.run"
    RISK_READ = "risk.read"
    POLICY_READ = "policy.read"
    AUDIT_READ = "audit.read"


class ToolEffect(StrEnum):
    READ_ONLY = "read_only"
    RESEARCH_JOB = "research_job"
    PAPER_SIMULATION = "paper_simulation"


@dataclass(frozen=True, slots=True)
class AgentRequest:
    request_id: str
    task: str
    context: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, str) or not self.request_id.strip():
            raise ValueError("request_id must not be empty")
        if len(self.request_id) > 128 or any(c.isspace() for c in self.request_id):
            raise ValueError("request_id must be at most 128 non-whitespace characters")
        if not isinstance(self.task, str) or not self.task.strip():
            raise ValueError("task must not be empty")
        if len(self.task) > 10_000:
            raise ValueError("task must not exceed 10,000 characters")
        if not isinstance(self.context, Mapping):
            raise TypeError("context must be a mapping")
        # Context is passed to an LLM provider; reject arbitrary Python objects
        # and non-finite numbers before they reach a prompt serializer.
        import json

        try:
            encoded_context = json.dumps(dict(self.context), allow_nan=False)
            if len(encoded_context.encode("utf-8")) > 65_536:
                raise ValueError("context exceeds the 64 KB limit")
        except (TypeError, ValueError) as exc:
            raise ValueError("context must contain only finite JSON-compatible values") from exc
        object.__setattr__(self, "context", dict(self.context))


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    kind: str
    identifier: str
    source: str
    observed_at: datetime | None = None
    sha256: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("kind", "identifier", "source"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must not be empty")
        if self.observed_at is not None:
            if (
                not isinstance(self.observed_at, datetime)
                or self.observed_at.tzinfo is None
                or self.observed_at.utcoffset() is None
            ):
                raise ValueError("observed_at must be timezone-aware")
            object.__setattr__(self, "observed_at", self.observed_at.astimezone(UTC))
        if self.sha256 is not None and (
            not isinstance(self.sha256, str)
            or not _SHA256_PATTERN.fullmatch(self.sha256)
        ):
            raise ValueError("sha256 must be a lowercase 64-character digest")


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str
    arguments: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("tool name must not be empty")
        if not isinstance(self.arguments, Mapping):
            raise TypeError("tool arguments must be a mapping")
        object.__setattr__(self, "arguments", dict(self.arguments))


@dataclass(frozen=True, slots=True)
class AgentPlan:
    summary: str
    tool_calls: tuple[ToolCall, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()
    continue_after_tools: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.summary, str) or not self.summary.strip():
            raise ValueError("plan summary must not be empty")
        if any(not isinstance(call, ToolCall) for call in self.tool_calls):
            raise TypeError("tool_calls must contain ToolCall objects")
        if any(not isinstance(item, EvidenceRef) for item in self.evidence):
            raise TypeError("evidence must contain EvidenceRef objects")
        if not isinstance(self.continue_after_tools, bool):
            raise TypeError("continue_after_tools must be a boolean")
        if self.continue_after_tools and not self.tool_calls:
            raise ValueError("continue_after_tools requires at least one tool call")


@dataclass(frozen=True, slots=True)
class AgentToolResult:
    tool_name: str
    effect: ToolEffect
    output: object


@dataclass(frozen=True, slots=True)
class AgentExecution:
    request_id: str
    agent: AgentRole
    summary: str
    tool_results: tuple[AgentToolResult, ...]
    evidence: tuple[EvidenceRef, ...]
