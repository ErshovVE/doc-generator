from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from PIL import Image

from docgen.extract import refine
from docgen.extract.llm_vision_backend import _LLMVisionBackend
from docgen.extract.schema import TemplateBlock


def _tool_use_response(blocks: List[Dict[str, Any]]) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input={"blocks": blocks})])


def _text_response(text: str) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)])


class _FakeMessages:
    """Returns queued canned responses in order, one per `.create()` call."""

    def __init__(self, responses: List[SimpleNamespace]):
        self._responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return self._responses.pop(0)


class _FakeClient:
    def __init__(self, responses: List[SimpleNamespace]):
        self.messages = _FakeMessages(responses)


def _tiny_image() -> Image.Image:
    return Image.new("RGB", (10, 10), color="white")


def test_analyze_parses_tool_use_response_into_template_blocks():
    structured = _tool_use_response(
        [
            {"type": "heading", "text": "Sample Contract", "level": 1},
            {
                "type": "table",
                "table_rows": [
                    [{"text": "Name", "is_header": True}, {"text": "Value", "is_header": True}],
                    [{"text": "Company", "is_header": False}, {"text": "Acme LLC", "is_header": False}],
                ],
                "table_border_style": "full",
            },
        ]
    )
    transcript = _text_response("Sample Contract\nName Value\nCompany Acme LLC")

    client = _FakeClient([structured, transcript])
    backend = _LLMVisionBackend(client=client)

    blocks = backend.analyze(_tiny_image())

    assert [b.type for b in blocks] == ["heading", "table"]
    heading = blocks[0]
    assert heading.text == "Sample Contract"
    assert heading.slots == []
    assert heading.page_index == 0  # caller (pipeline.py) overwrites this later

    table = blocks[1]
    assert table.table_border_style == "full"
    assert table.table_rows is not None
    assert table.table_rows[0][0].text == "Name"


def test_analyze_drops_invalid_table_border_style():
    structured = _tool_use_response(
        [{"type": "table", "table_rows": [[{"text": "x"}]], "table_border_style": "grid"}]
    )
    transcript = _text_response("x")

    client = _FakeClient([structured, transcript])
    backend = _LLMVisionBackend(client=client)

    blocks = backend.analyze(_tiny_image())

    assert blocks[0].table_border_style is None  # invalid enum value rejected, not passed through


def test_analyze_skips_malformed_block_and_cell_shapes_instead_of_crashing():
    structured = _tool_use_response(
        [
            "not a dict",  # malformed block: skipped, not crashed on
            {"type": "paragraph", "text": "Good block"},
            {"type": "table", "table_rows": "not a list of rows"},  # malformed table_rows: treated as no table
            {"type": "table", "table_rows": [["not a dict cell"], [{"text": "kept"}]]},
        ]
    )
    transcript = _text_response("Good block\nkept")

    client = _FakeClient([structured, transcript])
    backend = _LLMVisionBackend(client=client)

    blocks = backend.analyze(_tiny_image())

    assert [b.type for b in blocks] == ["paragraph", "table", "table"]
    assert blocks[0].text == "Good block"
    assert blocks[1].table_rows is None
    assert blocks[2].table_rows[0] == []  # the malformed ("not a dict") cell was dropped, not crashed on
    assert blocks[2].table_rows[1][0].text == "kept"


def test_init_without_api_key_raises_runtime_error(monkeypatch: pytest.MonkeyPatch):
    # Force the anthropic branch and clear its key regardless of the
    # ambient environment -- LLM_PROVIDER/OPENAI_API_KEY may be set
    # (e.g. the sandbox's docker-compose env), which would otherwise
    # take the openai branch instead and build a client successfully.
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(RuntimeError):
        _LLMVisionBackend(client=None)


def test_refine_blocks_returns_unchanged_when_similarity_already_high():
    structured = [TemplateBlock(type="paragraph", page_index=0, text="hello world")]
    transcript = "hello world"

    class _NeverCalledBackend:
        def _extract_structured(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("should not be called when similarity is already high")

    result = refine.refine_blocks(structured, transcript, _NeverCalledBackend(), page_image=None)

    assert result == structured


def test_refine_blocks_retries_once_and_returns_corrected_when_better():
    structured = [TemplateBlock(type="paragraph", page_index=0, text="totally wrong text")]
    corrected = [TemplateBlock(type="paragraph", page_index=0, text="hello world")]
    transcript = "hello world"

    class _FakeRefineBackend:
        def __init__(self) -> None:
            self.correction_calls = 0

        def _extract_structured(self, page_image: Any, correction_hint: str = None) -> Any:
            self.correction_calls += 1
            assert correction_hint is not None
            return corrected

    backend = _FakeRefineBackend()
    result = refine.refine_blocks(structured, transcript, backend, page_image=None)

    assert backend.correction_calls == 1
    assert result == corrected


def test_refine_blocks_max_iterations_zero_short_circuits():
    structured = [TemplateBlock(type="paragraph", page_index=0, text="totally wrong text")]
    transcript = "hello world"

    class _NeverCalledBackend:
        def _extract_structured(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("should not be called when max_iterations is 0")

    result = refine.refine_blocks(structured, transcript, _NeverCalledBackend(), page_image=None, max_iterations=0)

    assert result == structured


@pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs a real Anthropic API key")
def test_analyze_real_api_smoke():
    backend = _LLMVisionBackend()
    blocks = backend.analyze(_tiny_image())
    assert isinstance(blocks, list)


def test_truncated_response_warns(monkeypatch):
    monkeypatch.setenv("LLM_MAX_TOKENS", "123")
    structured = _tool_use_response([{"type": "paragraph", "text": "cut"}])
    structured.stop_reason = "max_tokens"
    client = _FakeClient([structured, _text_response("cut")])
    backend = _LLMVisionBackend(client=client)
    with pytest.warns(RuntimeWarning, match="truncated at max_tokens=123"):
        backend.analyze(_tiny_image())
    assert client.messages.calls[0]["max_tokens"] == 123
