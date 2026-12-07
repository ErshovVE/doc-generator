from __future__ import annotations

import json
import sys
from types import ModuleType, SimpleNamespace
from typing import Any, ClassVar

import pytest

from docgen.extract.llm_clients import (
    G4FClient,
    VisionBackendConfigError,
    _OpenAICompatibleClient,
    build_default_client_and_model,
)


def test_build_default_client_and_model_defaults_to_anthropic(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)

    client, model = build_default_client_and_model()

    assert model == "claude-sonnet-5"
    assert hasattr(client, "messages")


def test_build_default_client_and_model_reads_llm_model_override(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("LLM_MODEL", "claude-opus-5")
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)

    _client, model = build_default_client_and_model()

    assert model == "claude-opus-5"


def test_build_default_client_and_model_anthropic_missing_key_raises(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)

    with pytest.raises(VisionBackendConfigError):
        build_default_client_and_model()


def test_build_default_client_and_model_empty_key_raises(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    with pytest.raises(VisionBackendConfigError):
        build_default_client_and_model()

    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    with pytest.raises(VisionBackendConfigError):
        build_default_client_and_model()


def test_build_default_client_and_model_openai_provider(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)

    client, model = build_default_client_and_model()

    assert model == "gpt-4o"
    assert isinstance(client, _OpenAICompatibleClient)


def test_build_default_client_and_model_openai_missing_key_raises(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(VisionBackendConfigError):
        build_default_client_and_model()


def test_build_default_client_and_model_unknown_provider_raises(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "not-a-real-provider")

    with pytest.raises(VisionBackendConfigError):
        build_default_client_and_model()


def test_build_default_client_and_model_openai_reads_reasoning_effort(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.setenv("LLM_REASONING_EFFORT", "none")

    client, _model = build_default_client_and_model()

    assert client.messages._reasoning_effort == "none"


def test_build_default_client_and_model_openai_reasoning_effort_unset_by_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)

    client, _model = build_default_client_and_model()

    assert client.messages._reasoning_effort is None


class _FakeToolCall:
    def __init__(self, name: str, arguments: str):
        self.function = SimpleNamespace(name=name, arguments=arguments)


class _FakeOpenAICompletions:
    """Records the translated request and returns one canned response."""

    def __init__(self, response: SimpleNamespace):
        self._response = response
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return self._response


class _FakeOpenAIRawClient:
    def __init__(self, response: SimpleNamespace):
        self.chat = SimpleNamespace(completions=_FakeOpenAICompletions(response))


def _tool_call_response(name: str, arguments: dict[str, Any]) -> SimpleNamespace:
    message = SimpleNamespace(content=None, tool_calls=[_FakeToolCall(name, json.dumps(arguments))])
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _text_response(text: str) -> SimpleNamespace:
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_openai_adapter_translates_tool_call_response_into_anthropic_shape():
    raw_response = _tool_call_response("extract_blocks", {"blocks": [{"type": "paragraph", "text": "hi"}]})
    raw_client = _FakeOpenAIRawClient(raw_response)
    client = _OpenAICompatibleClient(raw_client)

    result = client.messages.create(
        model="gpt-4o",
        max_tokens=1024,
        tools=[{"name": "extract_blocks", "description": "d", "input_schema": {"type": "object"}}],
        tool_choice={"type": "tool", "name": "extract_blocks"},
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "abc123"}},
                    {"type": "text", "text": "prompt"},
                ],
            }
        ],
    )

    assert result.content[0].type == "tool_use"
    assert result.content[0].input == {"blocks": [{"type": "paragraph", "text": "hi"}]}

    sent = raw_client.chat.completions.calls[0]
    assert sent["tools"][0]["function"]["name"] == "extract_blocks"
    assert sent["tool_choice"] == {"type": "function", "function": {"name": "extract_blocks"}}
    image_block = sent["messages"][0]["content"][0]
    assert image_block["type"] == "image_url"
    assert image_block["image_url"]["url"] == "data:image/png;base64,abc123"


def test_openai_adapter_forwards_reasoning_effort_when_set():
    raw_response = _text_response("ok")
    raw_client = _FakeOpenAIRawClient(raw_response)
    client = _OpenAICompatibleClient(raw_client, reasoning_effort="none")

    client.messages.create(model="qwen/qwen3.6-27b", max_tokens=1024, messages=[{"role": "user", "content": []}])

    assert raw_client.chat.completions.calls[0]["reasoning_effort"] == "none"


def test_openai_adapter_omits_reasoning_effort_when_unset():
    raw_response = _text_response("ok")
    raw_client = _FakeOpenAIRawClient(raw_response)
    client = _OpenAICompatibleClient(raw_client)

    client.messages.create(model="gpt-4o", max_tokens=1024, messages=[{"role": "user", "content": []}])

    assert "reasoning_effort" not in raw_client.chat.completions.calls[0]


def test_openai_adapter_translates_plain_text_response():
    raw_response = _text_response("transcribed text")
    client = _OpenAICompatibleClient(_FakeOpenAIRawClient(raw_response))

    result = client.messages.create(
        model="gpt-4o",
        max_tokens=1024,
        messages=[{"role": "user", "content": [{"type": "text", "text": "transcribe this"}]}],
    )

    assert result.content[0].type == "text"
    assert result.content[0].text == "transcribed text"


def test_openai_adapter_reports_invalid_tool_arguments_clearly():
    message = SimpleNamespace(content=None, tool_calls=[_FakeToolCall("extract_blocks", '{"blocks": [')])
    raw_client = _FakeOpenAIRawClient(SimpleNamespace(choices=[SimpleNamespace(message=message)]))
    client = _OpenAICompatibleClient(raw_client)
    with pytest.raises(ValueError, match="extract_blocks"):
        client.messages.create(model="m", max_tokens=10, messages=[])


def test_openai_adapter_maps_length_finish_reason_to_max_tokens():
    message = SimpleNamespace(content="partial", tool_calls=None)
    choice = SimpleNamespace(message=message, finish_reason="length")
    client = _OpenAICompatibleClient(_FakeOpenAIRawClient(SimpleNamespace(choices=[choice])))
    response = client.messages.create(model="m", max_tokens=10, messages=[])
    assert response.stop_reason == "max_tokens"


# --- g4f provider -----------------------------------------------------------


class _FakeG4FClient:
    """Stands in for g4f.client.Client: records constructor kwargs and
    reuses the fake OpenAI chat.completions shape (g4f's is the same)."""

    instances: ClassVar[list[_FakeG4FClient]] = []

    def __init__(self, **kwargs: Any):
        self.init_kwargs = kwargs
        self.chat = SimpleNamespace(completions=_FakeOpenAICompletions(_text_response("ok")))
        _FakeG4FClient.instances.append(self)


@pytest.fixture
def fake_g4f(monkeypatch: pytest.MonkeyPatch):
    g4f_module = ModuleType("g4f")
    client_module = ModuleType("g4f.client")
    client_module.Client = _FakeG4FClient
    g4f_module.client = client_module
    monkeypatch.setitem(sys.modules, "g4f", g4f_module)
    monkeypatch.setitem(sys.modules, "g4f.client", client_module)
    _FakeG4FClient.instances = []
    for var in ("G4F_MODEL", "LLM_MODEL", "G4F_PROVIDER", "G4F_API_KEY", "G4F_BASE_URL", "G4F_PROXY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "g4f")
    return _FakeG4FClient


_EXTRACT_TOOL = {
    "name": "extract_blocks",
    "description": "Report blocks.",
    "input_schema": {"type": "object", "properties": {"blocks": {"type": "array"}}, "required": ["blocks"]},
}


def _call_with_tool(client: G4FClient) -> SimpleNamespace:
    return client.messages.create(
        model="gpt-4o",
        max_tokens=1024,
        tools=[_EXTRACT_TOOL],
        tool_choice={"type": "tool", "name": "extract_blocks"},
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "abc123"}},
                    {"type": "text", "text": "prompt"},
                ],
            }
        ],
    )


def test_build_default_client_and_model_g4f_needs_no_api_key(fake_g4f):
    client, model = build_default_client_and_model()

    assert isinstance(client, G4FClient)
    assert model == "gpt-4o"
    assert fake_g4f.instances[0].init_kwargs == {}


def test_build_default_client_and_model_g4f_reads_model_and_provider_env(fake_g4f, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("G4F_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("G4F_PROVIDER", "PollinationsAI")
    monkeypatch.setenv("G4F_API_KEY", "k")
    monkeypatch.setenv("G4F_BASE_URL", "http://localhost:1337/v1")
    monkeypatch.setenv("G4F_PROXY", "http://127.0.0.1:8080")

    _client, model = build_default_client_and_model()

    assert model == "gemini-2.5-flash"
    assert fake_g4f.instances[0].init_kwargs == {
        "provider": "PollinationsAI",
        "api_key": "k",
        "base_url": "http://localhost:1337/v1",
        "proxies": "http://127.0.0.1:8080",
    }


def test_build_default_client_and_model_g4f_missing_package_raises(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LLM_PROVIDER", "g4f")
    monkeypatch.setitem(sys.modules, "g4f", None)
    monkeypatch.setitem(sys.modules, "g4f.client", None)

    with pytest.raises(VisionBackendConfigError, match="g4f"):
        build_default_client_and_model()


def test_g4f_adapter_emulates_tool_call_via_json_prompt():
    raw_client = _FakeOpenAIRawClient(_text_response('{"blocks": [{"type": "paragraph", "text": "hi"}]}'))
    client = G4FClient(raw_client)

    result = _call_with_tool(client)

    assert result.content[0].type == "tool_use"
    assert result.content[0].input == {"blocks": [{"type": "paragraph", "text": "hi"}]}
    sent = raw_client.chat.completions.calls[0]
    # Free g4f providers mostly ignore/reject `tools`, so they are not sent.
    assert "tools" not in sent and "tool_choice" not in sent
    content = sent["messages"][0]["content"]
    assert content[0] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc123"}}
    instruction = content[-1]["text"]
    assert "extract_blocks" in instruction and '"required": ["blocks"]' in instruction


def test_g4f_adapter_parses_json_wrapped_in_fence_and_chatter():
    reply = 'Sure! Here it is:\n```json\n{"blocks": []}\n```\nHope that helps.'
    client = G4FClient(_FakeOpenAIRawClient(_text_response(reply)))

    result = _call_with_tool(client)

    assert result.content[0].input == {"blocks": []}


def test_g4f_adapter_prefers_native_tool_calls_when_provider_returns_them():
    raw_client = _FakeOpenAIRawClient(_tool_call_response("extract_blocks", {"blocks": [1]}))
    client = G4FClient(raw_client)

    result = _call_with_tool(client)

    assert result.content[0].type == "tool_use"
    assert result.content[0].input == {"blocks": [1]}


def test_g4f_adapter_reports_unparseable_json_reply_clearly():
    client = G4FClient(_FakeOpenAIRawClient(_text_response("I cannot read this image.")))

    with pytest.raises(ValueError, match="extract_blocks"):
        _call_with_tool(client)


def test_g4f_adapter_passes_plain_text_through_without_tools():
    raw_client = _FakeOpenAIRawClient(_text_response("transcribed text"))
    client = G4FClient(raw_client)

    result = client.messages.create(
        model="gpt-4o",
        max_tokens=1024,
        messages=[{"role": "user", "content": [{"type": "text", "text": "transcribe"}]}],
    )

    assert result.content[0].type == "text"
    assert result.content[0].text == "transcribed text"
    assert raw_client.chat.completions.calls[0]["messages"][0]["content"] == [{"type": "text", "text": "transcribe"}]


def test_g4f_adapter_maps_length_finish_reason_to_max_tokens():
    message = SimpleNamespace(content="partial", tool_calls=None)
    choice = SimpleNamespace(message=message, finish_reason="length")
    client = G4FClient(_FakeOpenAIRawClient(SimpleNamespace(choices=[choice])))

    response = client.messages.create(model="m", max_tokens=10, messages=[])

    assert response.stop_reason == "max_tokens"
