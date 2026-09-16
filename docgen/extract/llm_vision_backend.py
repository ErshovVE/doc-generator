"""
The `llm_vision` VisionBackend: calls a real vision-capable Anthropic
model to produce structured TemplateBlocks from a page image, cross-checks
that structured extraction against an independent raw-OCR transcription of
the same image, and hands both to refine.refine_blocks for the bounded
self-correction loop.

Heavy import (`anthropic`) stays lazy -- only touched when this backend is
actually selected, mirroring docgen/content/__init__.py::get_content_source
and this package's own vision_backends.py docstring ("a 'none'-only run
must never require torch/paddle to be installed").
"""
from __future__ import annotations

import base64
import io
import os
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from . import compare, refine
from .schema import TableBorderStyle, TemplateBlock, TemplateTableCell

if TYPE_CHECKING:
    from PIL.Image import Image

_VALID_BLOCK_TYPES = {"heading", "paragraph", "table", "image", "list"}
_VALID_BORDER_STYLES = {"none", "full", "horizontal_only"}

_EXTRACT_BLOCKS_TOOL = {
    "name": "extract_blocks",
    "description": "Report the structural blocks found on this document page image, in reading order.",
    "input_schema": {
        "type": "object",
        "properties": {
            "blocks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": ["heading", "paragraph", "table", "image", "list"]},
                        "text": {"type": ["string", "null"]},
                        "level": {"type": "integer"},
                        "table_rows": {
                            "type": ["array", "null"],
                            "items": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "text": {"type": "string"},
                                        "is_header": {"type": "boolean"},
                                        "row_span": {"type": "integer"},
                                        "col_span": {"type": "integer"},
                                    },
                                    "required": ["text"],
                                },
                            },
                        },
                        "table_border_style": {
                            "type": ["string", "null"],
                            "enum": ["none", "full", "horizontal_only", None],
                        },
                        "image_alt": {"type": ["string", "null"]},
                    },
                    "required": ["type"],
                },
            },
        },
        "required": ["blocks"],
    },
}

_STRUCTURED_PROMPT = (
    "Analyze this document page image and report every structural block "
    "(heading, paragraph, table, image, list) in top-to-bottom reading "
    "order, via the extract_blocks tool. For tables, include every row's "
    "cells with their exact text. Do not classify or redact any content "
    "-- return text verbatim, including numbers, IDs, and dates."
)

_TRANSCRIPTION_PROMPT = (
    "Transcribe all visible text on this document page image, top to "
    "bottom, left to right within each line. No commentary, no formatting "
    "markup, no summarization -- just the raw text as it appears."
)


class VisionBackendConfigError(RuntimeError):
    """Raised only for a user-fixable llm_vision setup problem (missing
    package/API key) -- deliberately its own type, not a bare RuntimeError,
    so __main__.py's CLI-boundary catch can be narrow: an unrelated
    RuntimeError from elsewhere in the pipeline (render_pages, pdfplumber,
    PIL, ...) must surface with its real traceback, not get silently
    downgraded to a clean one-line SystemExit as if it were this."""


def _default_anthropic_client() -> Any:
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover - exercised only when uninstalled
        raise VisionBackendConfigError(
            "the 'llm_vision' backend requires the 'anthropic' package; install it "
            "with `pip install anthropic`"
        ) from exc

    try:
        api_key = os.environ["ANTHROPIC_API_KEY"]
    except KeyError as exc:
        raise VisionBackendConfigError(
            "the 'llm_vision' backend requires the ANTHROPIC_API_KEY environment "
            "variable to be set"
        ) from exc

    return anthropic.Anthropic(api_key=api_key)


def _image_to_base64_png(image: "Image") -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _image_content_block(image: "Image") -> Dict[str, Any]:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": _image_to_base64_png(image),
        },
    }


def _coerce_border_style(value: Any) -> Optional[TableBorderStyle]:
    if value in _VALID_BORDER_STYLES:
        return value
    return None


def _parse_table_rows(raw_rows: Any) -> Optional[List[List[TemplateTableCell]]]:
    # Defensive against a malformed tool-use payload (the JSON schema
    # constrains shape but not enough to rule out the model nesting the
    # wrong type somewhere) -- skip a malformed row/cell rather than
    # letting a raw AttributeError/TypeError crash the whole page's
    # analyze() call, same "reject, don't trust blindly" instinct as
    # _coerce_border_style below.
    if not raw_rows or not isinstance(raw_rows, list):
        return None
    rows: List[List[TemplateTableCell]] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, list):
            continue
        cells = [
            TemplateTableCell(
                text=raw_cell.get("text", ""),
                row_span=raw_cell.get("row_span", 1),
                col_span=raw_cell.get("col_span", 1),
                is_header=raw_cell.get("is_header", False),
            )
            for raw_cell in raw_row
            if isinstance(raw_cell, dict)
        ]
        rows.append(cells)
    return rows or None


def _parse_blocks(raw_blocks: Any) -> List[TemplateBlock]:
    if not isinstance(raw_blocks, list):
        return []
    blocks: List[TemplateBlock] = []
    for raw in raw_blocks:
        if not isinstance(raw, dict):
            continue
        block_type = raw.get("type")
        if block_type not in _VALID_BLOCK_TYPES:
            continue
        blocks.append(
            TemplateBlock(
                type=block_type,
                page_index=0,  # caller (pipeline.py) sets the real page_index
                text=raw.get("text"),
                level=raw.get("level", 1),
                table_rows=_parse_table_rows(raw.get("table_rows")),
                image_alt=raw.get("image_alt"),
                table_border_style=_coerce_border_style(raw.get("table_border_style")),
            )
        )
    return blocks


class _LLMVisionBackend:
    def __init__(self, client: Any = None, model: str = "claude-sonnet-5"):
        self._client = client or _default_anthropic_client()
        self._model = model
        self._max_refine_iterations = 1
        self._refine_threshold = 0.90
        # Per-page similarity scores/diffs, for --refine-log; pipeline.py
        # reads this attribute via hasattr (duck-typed, not part of the
        # VisionBackend Protocol -- other backends have no log to offer).
        self.refine_log: List[Dict[str, Any]] = []

    def configure_refine(self, max_iterations: int) -> None:
        self._max_refine_iterations = max_iterations

    def analyze(self, page_image: "Image") -> List[TemplateBlock]:
        structured = self._extract_structured(page_image)
        transcript = self._extract_raw_text(page_image)
        score_before = compare.similarity(compare.block_text(structured), transcript)

        result = refine.refine_blocks(
            structured,
            transcript,
            self,
            page_image,
            max_iterations=self._max_refine_iterations,
            threshold=self._refine_threshold,
        )

        score_after = compare.similarity(compare.block_text(result), transcript)
        self.refine_log.append(
            {
                "page": len(self.refine_log),
                "score_before": score_before,
                "score_after": score_after,
                "accepted": score_after >= self._refine_threshold,
            }
        )
        return result

    def _extract_structured(self, page_image: "Image", correction_hint: Optional[str] = None) -> List[TemplateBlock]:
        prompt = _STRUCTURED_PROMPT
        if correction_hint:
            prompt += (
                "\n\nYour previous extraction missed or misread the following text "
                f"spans compared to a raw transcription of the same image:\n{correction_hint}\n"
                "Re-extract the full set of blocks, correcting these spans while "
                "keeping any already-correct blocks unchanged."
            )

        response = self._client.messages.create(
            model=self._model,
            max_tokens=4096,
            tools=[_EXTRACT_BLOCKS_TOOL],
            tool_choice={"type": "tool", "name": "extract_blocks"},
            messages=[
                {
                    "role": "user",
                    "content": [_image_content_block(page_image), {"type": "text", "text": prompt}],
                }
            ],
        )

        for block in response.content:
            if getattr(block, "type", None) == "tool_use":
                raw_blocks = block.input.get("blocks", [])
                return _parse_blocks(raw_blocks)
        return []

    def _extract_raw_text(self, page_image: "Image") -> str:
        response = self._client.messages.create(
            model=self._model,
            max_tokens=4096,
            messages=[
                {
                    "role": "user",
                    "content": [_image_content_block(page_image), {"type": "text", "text": _TRANSCRIPTION_PROMPT}],
                }
            ],
        )

        texts = [block.text for block in response.content if getattr(block, "type", None) == "text"]
        return "\n".join(texts)
