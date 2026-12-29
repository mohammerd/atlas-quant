from __future__ import annotations

import json

import pytest

from atlas_quant.agents.contracts import AgentRequest
from atlas_quant.agents.profiles import get_agent_profile
from atlas_quant.agents.providers.openai_compatible import (
    AgentProviderError,
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
)
from atlas_quant.agents.contracts import AgentRole


class FakeResponse:
    def __init__(self, payload: object) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self, size: int = -1) -> bytes:
        return self._raw if size < 0 else self._raw[:size]


def envelope(content: str) -> dict[str, object]:
    return {"choices": [{"message": {"content": content}}]}


def test_openai_compatible_provider_parses_a_structured_plan_without_leaking_key():
    captured = {}

    def opener(request, *, timeout):
        captured["url"] = request.full_url
        captured["authorization"] = request.get_header("Authorization")
        captured["timeout"] = timeout
        captured["body"] = json.loads(request.data.decode("utf-8"))
        content = json.dumps(
            {
                "summary": "Inspect the requested market data.",
                "tool_calls": [
                    {"name": "market.data.summary", "arguments": {"dataset_id": "btc"}}
                ],
                "evidence": [],
                "continue_after_tools": True,
            }
        )
        return FakeResponse(envelope(content))

    secret = "test-secret-not-for-logs"
    config = OpenAICompatibleConfig(
        base_url="https://llm.example.test/v1",
        model="test-model",
        api_key=secret,
        timeout_seconds=9,
    )
    provider = OpenAICompatibleProvider(config, opener=opener)
    plan = provider.plan(
        profile=get_agent_profile(AgentRole.SCOUT),
        request=AgentRequest(request_id="request-1", task="Inspect BTC."),
        available_tools=({"name": "market.data.summary", "description": "Read one dataset."},),
    )

    assert captured["url"] == "https://llm.example.test/v1/chat/completions"
    assert captured["authorization"] == f"Bearer {secret}"
    assert captured["timeout"] == 9
    assert captured["body"]["model"] == "test-model"
    assert plan.tool_calls[0].name == "market.data.summary"
    assert plan.continue_after_tools is True
    assert secret not in repr(config)


def test_provider_requires_https_except_local_development():
    with pytest.raises(ValueError, match="HTTPS"):
        OpenAICompatibleConfig(base_url="http://llm.example.test/v1", model="test")
    local = OpenAICompatibleConfig(base_url="http://localhost:11434/v1", model="local-model")
    assert local.completion_url.endswith("/chat/completions")


def test_provider_rejects_chat_completion_url_as_base_url():
    with pytest.raises(ValueError, match="API root"):
        OpenAICompatibleConfig(
            base_url="https://llm.example.test/v1/chat/completions",
            model="test",
        )


def test_provider_rejects_invalid_structured_content_without_echoing_response():
    def opener(request, *, timeout):
        return FakeResponse(envelope("not-json secret-fragment"))

    provider = OpenAICompatibleProvider(
        OpenAICompatibleConfig(base_url="https://llm.example.test/v1", model="test"),
        opener=opener,
    )
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        provider.plan(
            profile=get_agent_profile(AgentRole.SCOUT),
            request=AgentRequest(request_id="request-2", task="Inspect data."),
            available_tools=(),
        )


def test_provider_rejects_non_json_context_before_network_call():
    called = False

    def opener(request, *, timeout):
        nonlocal called
        called = True
        return FakeResponse(envelope('{"summary":"done","tool_calls":[]}'))

    provider = OpenAICompatibleProvider(
        OpenAICompatibleConfig(base_url="https://llm.example.test/v1", model="test"),
        opener=opener,
    )
    with pytest.raises(ValueError, match="JSON-compatible"):
        request = AgentRequest(
            request_id="request-3",
            task="Inspect data.",
            context={"not_json": object()},
        )
        provider.plan(
            profile=get_agent_profile(AgentRole.SCOUT),
            request=request,
            available_tools=(),
        )
    assert called is False


def test_provider_uses_neon_ai_gateway_when_no_atlas_override(monkeypatch):
    monkeypatch.delenv("ATLAS_AGENT_BASE_URL", raising=False)
    monkeypatch.delenv("ATLAS_AGENT_API_KEY", raising=False)
    monkeypatch.setenv("NEON_AI_GATEWAY_BASE_URL", "https://gateway.example.test")
    monkeypatch.setenv("NEON_AI_GATEWAY_TOKEN", "gateway-secret")
    monkeypatch.setenv("ATLAS_AGENT_MODEL", "claude-sonnet-4-6")

    config = OpenAICompatibleConfig.from_environment()

    assert config.base_url == "https://gateway.example.test/v1"
    assert config.completion_url == "https://gateway.example.test/v1/chat/completions"
    assert config.model == "claude-sonnet-4-6"
    assert config.api_key == "gateway-secret"
    assert "gateway-secret" not in repr(config)


def test_explicit_atlas_provider_overrides_neon_ai_gateway(monkeypatch):
    monkeypatch.setenv("ATLAS_AGENT_BASE_URL", "https://custom-provider.example.test/v1")
    monkeypatch.setenv("ATLAS_AGENT_API_KEY", "custom-secret")
    monkeypatch.setenv("NEON_AI_GATEWAY_BASE_URL", "https://gateway.example.test")
    monkeypatch.setenv("NEON_AI_GATEWAY_TOKEN", "gateway-secret")
    monkeypatch.setenv("ATLAS_AGENT_MODEL", "custom-model")

    config = OpenAICompatibleConfig.from_environment()

    assert config.base_url == "https://custom-provider.example.test/v1"
    assert config.api_key == "custom-secret"
    assert config.model == "custom-model"


def test_provider_parses_array_of_text_blocks_from_claude_or_gemini(monkeypatch):
    captured = {}
    plan_json = json.dumps(
        {
            "summary": "Read the latest shared market snapshot.",
            "tool_calls": [{"name": "market.data.live_snapshot", "arguments": {"exchange": "binance", "symbol": "BTCUSDT"}}],
            "evidence": [],
            "continue_after_tools": True,
        }
    )

    def opener(request, *, timeout):
        captured["url"] = request.full_url
        return FakeResponse({
            "choices": [{
                "message": {
                    "content": [
                        {"type": "text", "text": plan_json}
                    ]
                }
            }]
        })

    provider = OpenAICompatibleProvider(
        OpenAICompatibleConfig(base_url="https://gateway.example.test/v1", model="claude-model"),
        opener=opener,
    )
    plan = provider.plan(
        profile=get_agent_profile(AgentRole.SCOUT),
        request=AgentRequest(request_id="request-blocks", task="Read BTC market data."),
        available_tools=({"name": "market.data.live_snapshot", "description": "Read latest snapshot."},),
    )

    assert captured["url"] == "https://gateway.example.test/v1/chat/completions"
    assert plan.summary == "Read the latest shared market snapshot."
    assert plan.tool_calls[0].name == "market.data.live_snapshot"
    assert plan.continue_after_tools is True


def test_provider_rejects_content_blocks_without_text():
    def opener(request, *, timeout):
        return FakeResponse({
            "choices": [{
                "message": {
                    "content": [{"type": "tool_use", "id": "tool-1"}]
                }
            }]
        })

    provider = OpenAICompatibleProvider(
        OpenAICompatibleConfig(base_url="https://gateway.example.test/v1", model="claude-model"),
        opener=opener,
    )
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        provider.plan(
            profile=get_agent_profile(AgentRole.SCOUT),
            request=AgentRequest(request_id="request-no-text", task="Read BTC market data."),
            available_tools=(),
        )
