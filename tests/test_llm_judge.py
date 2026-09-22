from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from PIL import Image

from docgen.samples.llm_judge import judge_render_fidelity


class _FakeMessages:
    def __init__(self, response: SimpleNamespace):
        self._response = response
        self.calls: List[Dict[str, Any]] = []

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return self._response


class _FakeClient:
    def __init__(self, response: SimpleNamespace):
        self.messages = _FakeMessages(response)


def _text_response(text: str) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)])


def _make_png(path: Path) -> Path:
    Image.new("RGB", (10, 10), color="white").save(path)
    return path


def test_judge_render_fidelity_sends_all_three_images_and_returns_verdict_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    original_png = _make_png(tmp_path / "original.png")
    generated_png = _make_png(tmp_path / "generated.png")
    diff_png = _make_png(tmp_path / "diff.png")

    fake_client = _FakeClient(_text_response("Looks close; alignment matches."))
    monkeypatch.setattr(
        "docgen.samples.llm_judge.build_default_client_and_model",
        lambda: (fake_client, "claude-sonnet-5"),
    )

    verdict = judge_render_fidelity(original_png, generated_png, diff_png)

    assert verdict == "Looks close; alignment matches."

    sent = fake_client.messages.calls[0]
    assert sent["model"] == "claude-sonnet-5"
    content = sent["messages"][0]["content"]
    image_blocks = [block for block in content if block["type"] == "image"]
    assert len(image_blocks) == 3
    for block in image_blocks:
        assert block["source"]["media_type"] == "image/png"
        assert block["source"]["data"]  # non-empty base64 payload


def test_image_block_downscales_a_tall_multi_page_render(tmp_path):
    import base64
    import io

    from PIL import Image

    from docgen.samples.llm_judge import _JUDGE_MAX_DIMENSION_PX, _image_block

    tall = tmp_path / "generated.png"
    Image.new("RGB", (1240, 9000), "white").save(tall)
    block = _image_block(tall)
    with Image.open(io.BytesIO(base64.b64decode(block["source"]["data"]))) as sent:
        assert max(sent.size) == _JUDGE_MAX_DIMENSION_PX
