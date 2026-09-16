"""
Bounded generate -> transcribe -> compare -> correct loop for the
llm_vision backend: a single-shot structured extraction is checked
against an independent raw-OCR transcription of the same image, and on
material mismatch the backend gets one more corrective attempt before
returning a best-effort result.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, List

from . import compare
from .schema import TemplateBlock

if TYPE_CHECKING:
    from PIL.Image import Image

    from .llm_vision_backend import _LLMVisionBackend


def refine_blocks(
    structured: List[TemplateBlock],
    transcript: str,
    backend: "_LLMVisionBackend",
    page_image: "Image",
    max_iterations: int = 1,
    threshold: float = 0.90,
) -> List[TemplateBlock]:
    """Return `structured` unchanged if it already agrees with `transcript`
    (or no retries are allowed); otherwise issue exactly one corrective
    re-prompt and return whichever attempt scores higher against
    `transcript`. Never raises on a still-low score -- a template with a
    flagged-low-confidence page is more useful than a crashed run."""
    score = compare.similarity(compare.block_text(structured), transcript)
    if score >= threshold or max_iterations <= 0:
        return structured

    hint = compare.diff_summary(compare.block_text(structured), transcript)
    corrected = backend._extract_structured(page_image, correction_hint=hint)
    corrected_score = compare.similarity(compare.block_text(corrected), transcript)

    if corrected_score > score:
        return corrected
    return structured
