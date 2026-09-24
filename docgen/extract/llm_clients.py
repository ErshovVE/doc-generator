"""
Pluggable LLM client construction for the `llm_vision` backend: builds
a real `anthropic.Anthropic` client, or a thin adapter around an
OpenAI-compatible or g4f client that speaks the same `.messages.create(...)`
shape `llm_vision_backend.py` already expects -- selected via the
LLM_PROVIDER environment variable, so that module needs zero changes to
support a second provider.

Both underlying SDKs already read their own api-key/base-url env vars
automatically (this is standard behavior in both `anthropic` and `openai`,
not something reimplemented here) -- this module only adds the provider
switch and, for `openai`, the request/response shape translation.

The `openai` adapter targets chat-completions-style vision + tool-calling
models (gpt-4o and similar) -- it always sends `max_tokens`, which those
models accept. A handful of newer reasoning-model endpoints (o1/o3,
gpt-5-class) reject `max_tokens` in favor of `max_completion_tokens`
instead; picking one of those as OPENAI_MODEL against a real OpenAI
endpoint will fail at request time, not at client construction:

    LLM_PROVIDER=anthropic (default)
        ANTHROPIC_API_KEY   (required)
        ANTHROPIC_BASE_URL  (optional -- custom endpoint/proxy)
        ANTHROPIC_MODEL or LLM_MODEL (optional, default "claude-sonnet-5")

    LLM_PROVIDER=openai
        OPENAI_API_KEY   (required)
        OPENAI_BASE_URL  (optional -- custom endpoint/proxy, e.g. Groq's
                          OpenAI-compatible https://api.groq.com/openai/v1)
        OPENAI_MODEL or LLM_MODEL (optional, default "gpt-4o")
        LLM_REASONING_EFFORT (optional -- forwarded as-is to the request's
                          `reasoning_effort` field for reasoning-capable
                          models that support one, e.g. Groq's hosted
                          qwen3/gpt-oss models. Set to "none" to disable
                          extended thinking on those models; anthropic
                          provider ignores this -- it has no equivalent
                          switch here.)

    LLM_PROVIDER=g4f   (gpt4free -- `pip install g4f`; no API key needed
                        for its free providers)
        G4F_MODEL or LLM_MODEL (optional, default "gpt-4o"; must be a
                          vision-capable model on the chosen provider)
        G4F_PROVIDER (optional -- a g4f provider name, e.g. "PollinationsAI";
                      unset lets g4f's AnyProvider pick/rotate one)
        G4F_API_KEY  (optional -- for g4f providers that need auth)
        G4F_BASE_URL (optional -- OpenAI-compatible endpoint, e.g. a local
                      `g4f api` server at http://localhost:1337/v1)
        G4F_PROXY    (optional -- proxy URL for g4f's outgoing requests)
      Free g4f providers mostly ignore native tool calling, so the adapter
      asks for the tool's arguments as a JSON reply instead (see
      _G4FMessages). Reliability and data handling depend on whichever
      third-party site g4f routes to -- don't send confidential pages.

    LLM_MAX_TOKENS (optional, any provider -- output-token budget per
                    llm_vision call, default 4096; raise it when extraction
                    warns that a response was truncated at max_tokens)
"""
from __future__ import annotations

import json
import os
import re
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

_DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5"
_DEFAULT_OPENAI_MODEL = "gpt-4o"
_DEFAULT_G4F_MODEL = "gpt-4o"


class VisionBackendConfigError(RuntimeError):
    """Raised only for a user-fixable llm_vision setup problem (missing
    package/API key/unknown provider) -- its own type so a CLI-boundary
    catch (docgen/extract/__main__.py) can stay narrow: an unrelated
    RuntimeError from elsewhere in the pipeline must surface with its
    real traceback, not get silently downgraded to a clean one-line
    SystemExit as if it were this. `llm_vision_backend.py` re-exports
    this exact class -- it is not redefined there."""


def _resolve_model(provider_env_var: str, fallback_default: str) -> str:
    return os.environ.get(provider_env_var) or os.environ.get("LLM_MODEL") or fallback_default


def _build_anthropic_client() -> Any:
    try:
        import anthropic
    except ImportError as exc:
        raise VisionBackendConfigError(
            "LLM_PROVIDER=anthropic requires the 'anthropic' package; install it with `pip install anthropic`"
        ) from exc

    if "ANTHROPIC_API_KEY" not in os.environ:
        raise VisionBackendConfigError(
            "LLM_PROVIDER=anthropic requires the ANTHROPIC_API_KEY environment variable to be set"
        )
    # No api_key/base_url kwargs: anthropic.Anthropic() reads
    # ANTHROPIC_API_KEY / ANTHROPIC_BASE_URL from the environment itself.
    return anthropic.Anthropic()


def _anthropic_tool_to_openai_function(tool: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool.get("description", ""),
            "parameters": tool["input_schema"],
        },
    }


def _anthropic_content_block_to_openai(block: Dict[str, Any]) -> Dict[str, Any]:
    if block.get("type") == "image":
        media_type = block["source"]["media_type"]
        data = block["source"]["data"]
        return {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}}
    if block.get("type") == "text":
        return {"type": "text", "text": block["text"]}
    raise ValueError(f"unsupported content block type for the openai adapter: {block.get('type')!r}")


class _OpenAICompatibleMessages:
    """Translates one `.create(...)` call shaped like
    `anthropic.Anthropic().messages.create(...)` into an OpenAI-compatible
    `chat.completions.create(...)` call, and translates the response back
    into the same tool_use/text `content` list shape
    `llm_vision_backend.py` already parses."""

    def __init__(self, raw_client: Any, reasoning_effort: Optional[str] = None):
        self._raw_client = raw_client
        self._reasoning_effort = reasoning_effort

    def create(
        self,
        *,
        model: str,
        max_tokens: int,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[Dict[str, Any]] = None,
        **_ignored: Any,
    ) -> SimpleNamespace:
        kwargs: Dict[str, Any] = {"model": model, "max_tokens": max_tokens, "messages": _to_openai_messages(messages)}
        if self._reasoning_effort:
            kwargs["reasoning_effort"] = self._reasoning_effort
        if tools:
            kwargs["tools"] = [_anthropic_tool_to_openai_function(tool) for tool in tools]
        if tool_choice and tool_choice.get("type") == "tool":
            kwargs["tool_choice"] = {"type": "function", "function": {"name": tool_choice["name"]}}

        response = self._raw_client.chat.completions.create(**kwargs)
        message = response.choices[0].message

        content = _tool_calls_to_content(message)
        if message.content:
            content.append(SimpleNamespace(type="text", text=message.content))
        return SimpleNamespace(content=content, stop_reason=_stop_reason(response))


class _OpenAICompatibleClient:
    def __init__(self, raw_client: Any, reasoning_effort: Optional[str] = None):
        self.messages = _OpenAICompatibleMessages(raw_client, reasoning_effort=reasoning_effort)


def _to_openai_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "role": message["role"],
            "content": [_anthropic_content_block_to_openai(block) for block in message["content"]],
        }
        for message in messages
    ]


def _tool_calls_to_content(message: Any) -> List[SimpleNamespace]:
    content: List[SimpleNamespace] = []
    for tool_call in getattr(message, "tool_calls", None) or []:
        try:
            tool_input = json.loads(tool_call.function.arguments or "{}")
        except json.JSONDecodeError as exc:
            # OpenAI-compatible endpoints (smaller hosted models in
            # particular) do occasionally return malformed arguments --
            # surface it as a clear error naming the tool, not a bare
            # JSONDecodeError from deep inside the adapter.
            raise ValueError(
                f"model returned invalid JSON arguments for tool {tool_call.function.name!r}: {exc}"
            ) from exc
        content.append(SimpleNamespace(type="tool_use", input=tool_input))
    return content


def _stop_reason(response: Any) -> Optional[str]:
    # Mapped to the anthropic-shaped stop_reason llm_vision_backend.py
    # checks for truncation.
    finish_reason = getattr(response.choices[0], "finish_reason", None)
    return "max_tokens" if finish_reason == "length" else finish_reason


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _forced_tool(
    tools: Optional[List[Dict[str, Any]]], tool_choice: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    if not tools:
        return None
    if tool_choice and tool_choice.get("type") == "tool":
        for tool in tools:
            if tool["name"] == tool_choice["name"]:
                return tool
    return tools[0]


def _with_json_instruction(openai_messages: List[Dict[str, Any]], tool: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Returns a copy of `openai_messages` whose last message gets a text
    part asking for the tool's arguments as a bare JSON object -- g4f's
    stand-in for native tool calling."""
    instruction = (
        f"Respond with ONLY one JSON object -- no prose, no markdown -- holding the arguments "
        f"for the `{tool['name']}` tool ({tool.get('description', '')}). It must validate against "
        f"this JSON schema:\n{json.dumps(tool['input_schema'])}"
    )
    last = openai_messages[-1]
    return [*openai_messages[:-1], {**last, "content": [*last["content"], {"type": "text", "text": instruction}]}]


def _parse_json_object_reply(text: Optional[str], tool_name: str) -> Dict[str, Any]:
    """Pulls one JSON object out of a free-form model reply: bare JSON, a
    ```json fenced block, or the outermost {...} span amid chatter."""
    raw = (text or "").strip()
    candidates = [raw, *_JSON_FENCE_RE.findall(raw)]
    start, end = raw.find("{"), raw.rfind("}")
    if 0 <= start < end:
        candidates.append(raw[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise ValueError(f"g4f model returned no parseable JSON object for tool {tool_name!r}: {raw[:200]!r}")


class _G4FMessages:
    """Same anthropic-shaped `.create(...)` contract as
    `_OpenAICompatibleMessages`, over `g4f.client.Client`. g4f's chat
    API is OpenAI-shaped (image_url data-URI parts included), but most of
    its free providers silently ignore `tools` -- so a requested tool is
    emulated: its schema goes into the prompt and the JSON reply is parsed
    back into a `tool_use` block. A provider that does return native
    tool_calls still wins."""

    def __init__(self, raw_client: Any):
        self._raw_client = raw_client

    def create(
        self,
        *,
        model: str,
        max_tokens: int,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[Dict[str, Any]] = None,
        **_ignored: Any,
    ) -> SimpleNamespace:
        openai_messages = _to_openai_messages(messages)
        tool = _forced_tool(tools, tool_choice)
        if tool is not None and openai_messages:
            openai_messages = _with_json_instruction(openai_messages, tool)

        response = self._raw_client.chat.completions.create(
            model=model, max_tokens=max_tokens, messages=openai_messages
        )
        message = response.choices[0].message

        content = _tool_calls_to_content(message)
        if tool is not None and not content:
            content = [SimpleNamespace(type="tool_use", input=_parse_json_object_reply(message.content, tool["name"]))]
        elif tool is None and message.content:
            content.append(SimpleNamespace(type="text", text=message.content))
        return SimpleNamespace(content=content, stop_reason=_stop_reason(response))


class G4FClient:
    def __init__(self, raw_client: Any):
        self.messages = _G4FMessages(raw_client)


def _build_openai_client() -> Any:
    try:
        import openai
    except ImportError as exc:
        raise VisionBackendConfigError(
            "LLM_PROVIDER=openai requires the 'openai' package; install it with `pip install openai`"
        ) from exc

    if "OPENAI_API_KEY" not in os.environ:
        raise VisionBackendConfigError(
            "LLM_PROVIDER=openai requires the OPENAI_API_KEY environment variable to be set"
        )
    # No api_key/base_url kwargs: openai.OpenAI() reads OPENAI_API_KEY /
    # OPENAI_BASE_URL from the environment itself.
    reasoning_effort = os.environ.get("LLM_REASONING_EFFORT")
    return _OpenAICompatibleClient(openai.OpenAI(), reasoning_effort=reasoning_effort)


# env var -> g4f.client.Client kwarg; each is passed only when set.
_G4F_CLIENT_ENV = {
    "G4F_PROVIDER": "provider",
    "G4F_API_KEY": "api_key",
    "G4F_BASE_URL": "base_url",
    "G4F_PROXY": "proxies",
}


def _build_g4f_client() -> G4FClient:
    try:
        from g4f.client import Client
    except ImportError as exc:
        raise VisionBackendConfigError(
            "LLM_PROVIDER=g4f requires the 'g4f' package; install it with `pip install g4f`"
        ) from exc

    client_kwargs = {kwarg: os.environ[var] for var, kwarg in _G4F_CLIENT_ENV.items() if os.environ.get(var)}
    return G4FClient(Client(**client_kwargs))


def build_default_client_and_model() -> Tuple[Any, str]:
    """The `llm_vision` backend's default factory: reads LLM_PROVIDER
    (default "anthropic") and returns a (client, model) pair, where
    `client` always exposes the anthropic-shaped `.messages.create(...)`
    interface regardless of provider."""
    provider = os.environ.get("LLM_PROVIDER", "anthropic").strip().lower()
    if provider == "anthropic":
        return _build_anthropic_client(), _resolve_model("ANTHROPIC_MODEL", _DEFAULT_ANTHROPIC_MODEL)
    if provider == "openai":
        return _build_openai_client(), _resolve_model("OPENAI_MODEL", _DEFAULT_OPENAI_MODEL)
    if provider == "g4f":
        return _build_g4f_client(), _resolve_model("G4F_MODEL", _DEFAULT_G4F_MODEL)
    raise VisionBackendConfigError(
        f"unknown LLM_PROVIDER: {provider!r} (expected 'anthropic', 'openai' or 'g4f')"
    )
