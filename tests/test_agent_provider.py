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



def _valid_plan_data() -> dict[str, object]:
    return {
        "summary": "Inspect the requested market data.",
        "tool_calls": [
            {"name": "market.data.summary", "arguments": {"dataset_id": "btc"}}
        ],
        "evidence": [
            {
                "kind": "dataset",
                "identifier": "btc-daily",
                "source": "workspace dataset registry",
                "observed_at": "2026-12-30T12:00:00Z",
                "sha256": "a" * 64,
            }
        ],
        "continue_after_tools": True,
    }


def _provider_for_payload(payload: object) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        OpenAICompatibleConfig(base_url="https://llm.example.test/v1", model="test-model"),
        opener=lambda request, *, timeout: FakeResponse(payload),
    )


def _invoke_payload(payload: object):
    return _provider_for_payload(payload).plan(
        profile=get_agent_profile(AgentRole.SCOUT),
        request=AgentRequest(request_id="strict-json-test", task="Inspect BTC data."),
        available_tools=(
            {"name": "market.data.summary", "description": "Read one validated dataset."},
        ),
    )


def test_provider_accepts_complete_json_fence_and_normalizes_evidence():
    content = " \`\`\`json\\n" + json.dumps(_valid_plan_data()) + "\\n\`\`\` "
    plan = _invoke_payload(envelope(content))

    assert plan.summary == "Inspect the requested market data."
    assert plan.tool_calls[0].name == "market.data.summary"
    assert plan.evidence[0].observed_at is not None
    assert plan.evidence[0].observed_at.utcoffset().total_seconds() == 0


@pytest.mark.parametrize(
    "content",
    [
        # Duplicate keys are ambiguous and must not be resolved last-key-wins.
        '{"summary":"first","summary":"second","tool_calls":[],"evidence":[],"continue_after_tools":false}',
        # Every top-level key is mandatory; unknown top-level keys are forbidden.
        '{"summary":"done","tool_calls":[],"evidence":[]}',
        '{"summary":"done","tool_calls":[],"evidence":[],"continue_after_tools":false,"extra":true}',
        # A string such as "false" must never be coerced into a boolean.
        '{"summary":"done","tool_calls":[],"evidence":[],"continue_after_tools":"false"}',
        # Tool calls have an exact contract and arguments must be an object.
        '{"summary":"done","tool_calls":[{"name":"market.data.summary","arguments":{},"extra":1}],"evidence":[],"continue_after_tools":false}',
        '{"summary":"done","tool_calls":[{"name":"market.data.summary","arguments":[] }],"evidence":[],"continue_after_tools":false}',
        '{"summary":"done","tool_calls":[{"name":"Shell.exec","arguments":{}}],"evidence":[],"continue_after_tools":false}',
        # Evidence kinds, timestamps and checksums are validated.
        '{"summary":"done","tool_calls":[],"evidence":[{"kind":"unknown","identifier":"x","source":"y"}],"continue_after_tools":false}',
        '{"summary":"done","tool_calls":[],"evidence":[{"kind":"dataset","identifier":"x","source":"y","observed_at":"2026-12-30T12:00:00"}],"continue_after_tools":false}',
        '{"summary":"done","tool_calls":[],"evidence":[{"kind":"dataset","identifier":"x","source":"y","sha256":"not-a-digest"}],"continue_after_tools":false}',
        # Non-finite numbers are not valid JSON values for tool arguments.
        '{"summary":"done","tool_calls":[{"name":"market.data.summary","arguments":{"limit":NaN}}],"evidence":[],"continue_after_tools":false}',
    ],
)
def test_provider_rejects_invalid_or_ambiguous_agent_plan_json(content: str):
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        _invoke_payload(envelope(content))


def test_provider_rejects_prose_around_json_instead_of_extracting_a_plan():
    content = "Here is the plan:\\n" + json.dumps(_valid_plan_data())
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        _invoke_payload(envelope(content))


def test_provider_rejects_truncated_provider_responses():
    payload = envelope(json.dumps(_valid_plan_data()))
    payload["choices"][0]["finish_reason"] = "length"
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        _invoke_payload(payload)


def test_provider_rejects_mixed_text_and_non_text_content_blocks():
    payload = {
        "choices": [
            {
                "message": {
                    "content": [
                        {"type": "text", "text": json.dumps(_valid_plan_data())},
                        {"type": "tool_use", "id": "untrusted-provider-tool"},
                    ]
                }
            }
        ]
    }
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        _invoke_payload(payload)


def test_provider_rejects_oversized_model_plan_before_json_parsing():
    content = json.dumps(
        {
            "summary": "x" * 260_000,
            "tool_calls": [],
            "evidence": [],
            "continue_after_tools": False,
        }
    )
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        _invoke_payload(envelope(content))


def test_provider_rejects_tool_arguments_that_are_too_deep_or_too_large():
    nested: object = "leaf"
    for _ in range(14):
        nested = {"next": nested}
    too_deep = _valid_plan_data()
    too_deep["tool_calls"] = [
        {"name": "market.data.summary", "arguments": {"nested": nested}}
    ]
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        _invoke_payload(envelope(json.dumps(too_deep)))

    too_large = _valid_plan_data()
    too_large["tool_calls"] = [
        {"name": "market.data.summary", "arguments": {"payload": "x" * 17_000}}
    ]
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        _invoke_payload(envelope(json.dumps(too_large)))


def test_provider_rejects_continue_after_tools_without_a_tool_call():
    data = _valid_plan_data()
    data["tool_calls"] = []
    data["continue_after_tools"] = True
    with pytest.raises(AgentProviderError, match="invalid structured plan"):
        _invoke_payload(envelope(json.dumps(data)))


def test_provider_does_not_retry_malformed_json_or_repeat_provider_cost():
    calls = 0

    def opener(request, *, timeout):
        nonlocal calls
        calls += 1
        return FakeResponse(envelope("not-json"))

    provider = OpenAICompatibleProvider(
        OpenAICompatibleConfig(base_url="https://llm.example.test/v1", model="test-model"),
        opener=opener,
    )
    with pytest.raises(AgentProviderError):
        provider.plan(
            profile=get_agent_profile(AgentRole.SCOUT),
            request=AgentRequest(request_id="no-retry", task="Inspect data."),
            available_tools=(),
        )
    assert calls == 1
