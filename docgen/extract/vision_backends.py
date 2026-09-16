"""
Pluggable OCR/layout-model backend registry, for pages with no PDF text
layer (scanned/photographed pages) and for user-supplied screenshots.

Mirrors docgen/content/__init__.py::get_content_source exactly: heavy,
backend-specific imports stay inside each `if` branch so selecting "none"
never touches them -- a "none"-only run must never require torch/paddle
to be installed.

Only "none" is actually implemented in this pass. "dots_ocr" and
"paddleocr_vl" are registered seams, not working integrations -- their
Python API shape wasn't verified before this plan (see the plan's Risks
section), so wiring a real call now would mean guessing it.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, List, Protocol

from .schema import TemplateBlock

if TYPE_CHECKING:
    from PIL.Image import Image


class VisionBackend(Protocol):
    def analyze(self, page_image: "Image") -> List[TemplateBlock]: ...


class _NoneBackend:
    """No-op: the caller (pipeline.py) falls back entirely to
    pdf_layout.py's native extraction for text-layer pages, and simply
    gets zero blocks for pages/screenshots with no text layer -- a
    documented v1 limitation, not a silent wrong answer."""

    def analyze(self, page_image: "Image") -> List[TemplateBlock]:
        return []


def get_vision_backend(name: str) -> VisionBackend:
    if name == "none":
        return _NoneBackend()
    if name == "dots_ocr":
        raise NotImplementedError(
            "vision backend 'dots_ocr' is not wired up yet -- this is a registered "
            "seam, not a working integration. Implement analyze() in a new "
            "dots_ocr_backend.py once the model's Python API is confirmed."
        )
    if name == "paddleocr_vl":
        raise NotImplementedError(
            "vision backend 'paddleocr_vl' is not wired up yet -- this is a registered "
            "seam, not a working integration. Implement analyze() in a new "
            "paddleocr_vl_backend.py once the model's Python API is confirmed."
        )
    if name == "llm_vision":
        from .llm_vision_backend import _LLMVisionBackend

        return _LLMVisionBackend()
    raise ValueError(
        f"unknown vision backend: {name!r} (expected 'none', 'dots_ocr', 'paddleocr_vl', 'llm_vision')"
    )
