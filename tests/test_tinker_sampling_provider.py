from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from atlas_quant.agents.contracts import AgentRequest, AgentRole
from atlas_quant.agents.profiles import get_agent_profile
from atlas_quant.agents.providers import build_agent_provider_from_environment
from atlas_quant.agents.providers.openai_compatible import AgentProviderError
from atlas_quant.agents.providers.tinker_sampling import (
    TinkerSamplingConfig,
    TinkerSamplingProvider,
    _safe_error_category,
)


class FakeParser:
    def __init__(self, messages):
        self.messages = messages

    def parse_tokens(self, tokens):
        assert tokens == [11, 22, 33]
        # Current tml-renderers returns ParseResult(messages=...).
        return SimpleNamespace(messages=self.messages)


class FakeRenderer:
    def __init__(self, messages):
        self.messages = messages
        self.rendered_messages = None

    def render_for_completion(self, messages):
        self.rendered_messages = messages
        return ("rendered-spans", FakeParser(self.messages))

    def stop(self):
        return [999]


class FakeFuture:
    def __init__(self, result):
        self._result = result

    def result(self):
        return self._result


class FakeSamplingClient:
    def __init__(self, result=None):
        self.result_value = result
        self.calls = []

    def sample(self, *, prompt, num_samples, sampling_params):
        self.calls.append(
            {
                "prompt": prompt,
                "num_samples": num_samples,
                "sampling_params": sampling_params,
            }
        )
        return FakeFuture(self.result_value)


class FakeOpenAIMessage:
    @staticmethod
    def from_openai_chat_dicts(messages):
        return messages

    @staticmethod
    def to_openai_chat_dicts(messages):
        return messages


class FakePrompt:
    def __init__(self, tokens):
        self._tokens = list(range(tokens))

    def to_ints(self):
        return self._tokens


def valid_plan() -> dict[str, object]:
    return {
        "summary": "Read the validated BTC market dataset.",
        "tool_calls": [
            {"name": "market.data.summary", "arguments": {"dataset_id": "btc-daily"}}
        ],
        "evidence": [
            {
                "kind": "dataset",
                "identifier": "btc-daily",
                "source": "operator-registered workspace dataset",
                "observed_at": "2026-12-30T12:00:00Z",
                "sha256": "a" * 64,
            }
        ],
        "continue_after_tools": True,
    }


def make_provider(
    *,
    plan_text: str | None = None,
    prompt_tokens: int = 1_000,
    stop_reason: str = "stop",
    config: TinkerSamplingConfig | None = None,
):
    if plan_text is None:
        plan_text = json.dumps(valid_plan())
    messages = [{"role": "assistant", "content": plan_text}]
    renderer = FakeRenderer(messages)
    sample_client = FakeSamplingClient(
        SimpleNamespace(
            sequences=[
                SimpleNamespace(
                    stop_reason=stop_reason,
                    tokens=[11, 22, 33],
                )
            ]
        )
    )
    params = {}

    def sampling_params_factory(**kwargs):
        params.update(kwargs)
        return kwargs

    provider = TinkerSamplingProvider(
        config or TinkerSamplingConfig(api_key="test-key-not-for-logs"),
        sampling_client=sample_client,
        renderer=renderer,
        chat_module=SimpleNamespace(OpenAIMessage=FakeOpenAIMessage),
        input_converter=lambda spans: FakePrompt(prompt_tokens),
        sampling_params_factory=sampling_params_factory,
    )
    return provider, renderer, sample_client, params


def execute(provider: TinkerSamplingProvider):
    return provider.plan(
        profile=get_agent_profile(AgentRole.SCOUT),
        request=AgentRequest(request_id="tinker-test", task="Inspect BTC data."),
        available_tools=(
            {
                "name": "market.data.summary",
                "description": "Read one validated dataset.",
            },
        ),
    )


def test_tinker_provider_samples_kimi_and_validates_atlas_json_plan():
    provider, renderer, sample_client, params = make_provider()

    plan = execute(provider)

    assert plan.summary == "Read the validated BTC market dataset."
    assert plan.tool_calls[0].name == "market.data.summary"
    assert plan.evidence[0].sha256 == "a" * 64
    assert plan.continue_after_tools is True
    assert renderer.rendered_messages[0]["role"] == "system"
    assert renderer.rendered_messages[1]["role"] == "user"
    assert sample_client.calls[0]["num_samples"] == 1
    assert params == {"max_tokens": 8192, "temperature": 0, "stop": [999]}


def test_tinker_config_hides_api_key_from_repr():
    config = TinkerSamplingConfig(api_key="secret-tinker-key")

    assert "secret-tinker-key" not in repr(config)
    assert config.model == "moonshotai/Kimi-K3.1-Pro:peft:262144"
    assert config.reasoning_effort == "max"


def test_tinker_config_rejects_models_without_a_matching_renderer_and_price():
    with pytest.raises(ValueError, match="currently supports only"):
        TinkerSamplingConfig(
            api_key="test-key",
            model="some-other-provider/model-with-different-pricing",
        )


def test_tinker_environment_rejects_unsupported_model_override(monkeypatch):
    monkeypatch.setenv("TINKER_API_KEY", "test-env-key")
    monkeypatch.setenv("ATLAS_AGENT_MODEL", "another/tinker-model")

    with pytest.raises(ValueError, match="currently supports only"):
        TinkerSamplingConfig.from_environment()


def test_tinker_environment_config_requires_secret_and_applies_limits(monkeypatch):
    monkeypatch.delenv("TINKER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="TINKER_API_KEY"):
        TinkerSamplingConfig.from_environment()

    monkeypatch.setenv("TINKER_API_KEY", "test-env-key")
    monkeypatch.setenv("ATLAS_AGENT_REASONING_EFFORT", "high")
    monkeypatch.setenv("ATLAS_AGENT_MAX_TOKENS", "2048")
    monkeypatch.setenv("ATLAS_TINKER_MAX_PROMPT_TOKENS", "12000")
    monkeypatch.setenv("ATLAS_AGENT_MAX_REQUEST_COST_USD", "0.10")

    config = TinkerSamplingConfig.from_environment()

    assert config.reasoning_effort == "high"
    assert config.max_tokens == 2048
    assert config.max_prompt_tokens == 12000
    assert config.max_request_cost_usd == pytest.approx(0.10)


def test_tinker_cost_ceiling_rejects_request_before_sampling():
    config = TinkerSamplingConfig(
        api_key="test-key",
        max_tokens=8192,
        max_prompt_tokens=100_000,
        max_request_cost_usd=0.25,
    )
    provider, _, sample_client, _ = make_provider(
        prompt_tokens=40_000,
        config=config,
    )

    with pytest.raises(AgentProviderError, match="spend ceiling"):
        execute(provider)

    assert sample_client.calls == []


def test_tinker_prompt_token_limit_rejects_request_before_sampling():
    config = TinkerSamplingConfig(
        api_key="test-key",
        max_tokens=1024,
        max_prompt_tokens=2_000,
        max_request_cost_usd=1.0,
    )
    provider, _, sample_client, _ = make_provider(prompt_tokens=2_001, config=config)

    with pytest.raises(AgentProviderError, match="prompt-token limit"):
        execute(provider)

    assert sample_client.calls == []


def test_tinker_rejects_truncated_sequence_without_parsing_it():
    provider, _, sample_client, _ = make_provider(stop_reason="length")

    with pytest.raises(AgentProviderError, match="truncated"):
        execute(provider)

    assert len(sample_client.calls) == 1


def test_tinker_rejects_malformed_model_json_without_retrying_or_tool_execution():
    provider, _, sample_client, _ = make_provider(
        plan_text='{"summary":"first","summary":"ambiguous"}'
    )

    with pytest.raises(
        AgentProviderError,
        match=r"response failed during Atlas plan validation \(ValueError\)",
    ):
        execute(provider)

    assert len(sample_client.calls) == 1


def test_tinker_rejects_response_without_final_assistant_text():
    provider, _, sample_client, _ = make_provider(plan_text="")

    # Replacing the parser output ensures a response with only a reasoning field is rejected.
    provider._renderer.messages = [
        {"role": "assistant", "reasoning_content": "private reasoning only"}
    ]

    with pytest.raises(
        AgentProviderError,
        match=r"response failed during assistant text extraction \(ValueError\)",
    ):
        execute(provider)


def test_provider_factory_selects_tinker_without_loading_secret_into_source(monkeypatch):
    monkeypatch.setenv("ATLAS_AGENT_PROVIDER", "tinker")
    monkeypatch.setenv("TINKER_API_KEY", "test-env-key")

    # The SDK is optional and is intentionally not imported until an actual provider
    # instance is created; replace it here to test environment selection without a call.
    import atlas_quant.agents.providers as providers

    captured = {}

    class FakeTinkerProvider:
        def __init__(self, config):
            captured["config"] = config

    monkeypatch.setattr(providers, "TinkerSamplingProvider", FakeTinkerProvider)

    provider = build_agent_provider_from_environment()

    assert isinstance(provider, FakeTinkerProvider)
    assert captured["config"].api_key == "test-env-key"


def test_provider_factory_rejects_unknown_provider(monkeypatch):
    monkeypatch.setenv("ATLAS_AGENT_PROVIDER", "unknown")

    with pytest.raises(ValueError, match="ATLAS_AGENT_PROVIDER"):
        build_agent_provider_from_environment()


def test_tinker_error_diagnostic_keeps_only_validated_http_status():
    class RateLimitError(Exception):
        status_code = 429

        def __str__(self):
            return "private response body and credential-like data"

    assert _safe_error_category(RateLimitError()) == "HTTP 429"


def test_tinker_error_diagnostic_falls_back_to_exception_type():
    class ProviderConnectionFailure(Exception):
        pass

    assert _safe_error_category(ProviderConnectionFailure("private detail")) == (
        "ProviderConnectionFailure"
    )


def test_tinker_response_error_reports_fixed_stage_without_private_exception_text():
    provider, renderer, _, _ = make_provider()

    class BrokenParser:
        def parse_tokens(self, tokens):
            raise TypeError("private model response must never be included")

    renderer.render_for_completion = lambda messages: ("rendered-spans", BrokenParser())

    with pytest.raises(
        AgentProviderError,
        match=r"response failed during token parsing \(TypeError\)",
    ) as failure:
        execute(provider)

    assert "private model response" not in str(failure.value)


def test_tinker_provider_unwraps_parse_result_before_openai_message_conversion():
    provider, _, sample_client, _ = make_provider()

    plan = execute(provider)

    assert plan.summary == "Read the validated BTC market dataset."
    assert plan.tool_calls[0].name == "market.data.summary"
    assert len(sample_client.calls) == 1
