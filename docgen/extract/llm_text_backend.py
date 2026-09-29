"""
The model builds the template of a PDF page that HAS a text layer: the
page's raw text layer -- every word with its box, font, size and color, plus
the drawn rules (underlines, table borders) -- goes to the LLM as text, and
the model returns the template blocks itself (structure, positions, styles).
docgen's own heuristic layout extraction (pdf_layout.extract_page_blocks) is
not involved; pages without a usable text layer go to llm_vision instead.

Same provider plumbing as llm_vision_backend.py (LLM_PROVIDER, see
llm_clients.py); selected by pipeline.py whenever the vision backend is
"llm_vision", so one flag means "the model builds the template" for every
page, from text when there is text and from the image when there isn't.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from . import compare
from .llm_clients import build_default_client_and_model
from .llm_vision_backend import _coerce_border_style, _parse_table_rows, _warn_if_truncated
from .pdf_layout import _normalize_font_name
from .schema import TemplateBlock

_VALID_BLOCK_TYPES = {"heading", "paragraph", "table", "image", "list"}
_VALID_ALIGNMENTS = {"left", "center", "right"}
# A laid-out form's block list is long (every block carries its box and
# style): a 4096-token cap cut real pages off mid-list.
_DEFAULT_MAX_TOKENS = 16384
# Drawn rects thinner than this (pt) in one direction are rules: fill-in
# underlines and table borders.
_RULE_MAX_THICKNESS_PT = 2.0

_NUMBER = {"type": ["number", "null"]}
_NUMBERS = {"type": ["array", "null"], "items": {"type": "number"}}

_BUILD_TEMPLATE_TOOL = {
    "name": "build_template",
    "description": "Report the template blocks of this document page, in reading order.",
    "input_schema": {
        "type": "object",
        "properties": {
            "page_margins": {
                "type": "object",
                "properties": {
                    "margin_top_pt": {"type": "number"},
                    "margin_bottom_pt": {"type": "number"},
                    "margin_left_pt": {"type": "number"},
                    "margin_right_pt": {"type": "number"},
                },
            },
            "blocks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": sorted(_VALID_BLOCK_TYPES)},
                        "text": {"type": ["string", "null"]},
                        "level": {"type": "integer"},
                        "bbox": {"type": "array", "items": {"type": "number"}},
                        "font_name": {"type": ["string", "null"]},
                        "font_size_pt": _NUMBER,
                        "bold": {"type": ["boolean", "null"]},
                        "italic": {"type": ["boolean", "null"]},
                        "alignment": {"type": ["string", "null"], "enum": ["left", "center", "right", None]},
                        "left_indent_pt": _NUMBER,
                        "space_before_pt": _NUMBER,
                        "line_pitch_pt": _NUMBER,
                        "tab_stops_pt": _NUMBERS,
                        "trailing_blank_width_pt": _NUMBER,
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
                        "table_column_widths_pt": _NUMBERS,
                        "table_row_heights_pt": _NUMBERS,
                        "table_font_size_pt": _NUMBER,
                        "table_border_style": {
                            "type": ["string", "null"],
                            "enum": ["none", "full", "horizontal_only", None],
                        },
                    },
                    "required": ["type"],
                },
            },
        },
        "required": ["page_margins", "blocks"],
    },
}

_PROMPT = """Below is the text layer of one PDF page: every word with its box, font, size and color, and the \
lines drawn on the page. Coordinates are PDF points, origin at the top-left corner, y growing down.

Build the page's template -- what a Word document needs to reproduce this page's layout -- and report it via \
the build_template tool. A Word document has no coordinates: it is a flow of paragraphs and tables from top to \
bottom, placed by page margins, spacing, indents, alignment, tab stops and fonts. Translate the coordinates \
below into exactly those:
- page_margins: DISTANCES from the page edges, never coordinates: margin_top_pt = top of the first \
line; margin_left_pt = left edge of body text; margin_right_pt = page width minus the right edge of the \
widest body text; margin_bottom_pt = page height minus the bottom of the last line.
Then the blocks, top to bottom in reading order:
- type: heading, paragraph, list, table or image.
- ONE BLOCK PER LINE OF THE PAGE. Only running body text that wraps at the right margin (a sentence \
continuing on the next line) is one multi-line paragraph; stacked separate lines (an address, a label \
column, a signature line) are separate blocks. A row of label + value on one line is one block (use \
tab_stops_pt for the x of each part after the first, and put a tab character before each part in text).
- text: the words verbatim, every word of the page exactly once (inside a table: in its cells).
- font_name, font_size_pt, bold, italic: from the block's words -- bold is true when most of its words' \
style is B or BI, italic when most are I or BI.
- left_indent_pt: the block's left edge minus margin_left_pt; 0 if flush. A line that simply STARTS \
further right (a label in the middle of the page) is placed with left_indent_pt.
- alignment: only "center" for a line whose middle is at the middle of the text area, and "right" for a \
line whose right edge is at the right margin (within a few points); otherwise leave it out (left).
- space_before_pt: the gap between the previous block's last line bottom and this block's first line top \
(0 for the first block) -- this is what moves a block down the page.
- line_pitch_pt: distance between consecutive line tops inside the block (or about 1.2 x font size).
- trailing_blank_width_pt: the width (x1 - x0 in RULES) of the drawn underline right after the text on the \
same row -- never wider: left_indent_pt + the text's width + trailing_blank_width_pt must fit in the text \
area (page width - margin_left_pt - margin_right_pt), or the line wraps.
- fill-in lines: every drawn underline is reproduced EXACTLY ONCE -- either as trailing_blank_width_pt of \
the label on the same row, or, when no text shares its row, as its own block with empty text positioned by \
left_indent_pt. Never both, and never type underscores ("___") or tabs into text to draw a line: text \
holds only the page's WORDS.
- tables: table_rows (cells with text, is_header, row_span, col_span), table_column_widths_pt and \
table_row_heights_pt from the drawn rules, table_font_size_pt, table_border_style (full, horizontal_only, none).
- bbox [x0, top, x1, bottom]: ONLY for an image block, to give its size; never for text or tables.
Do not summarize, translate or correct anything.

"""


def _max_tokens() -> int:
    raw = os.environ.get("LLM_MAX_TOKENS")
    try:
        return int(raw) if raw else _DEFAULT_MAX_TOKENS
    except ValueError:
        return _DEFAULT_MAX_TOKENS


def _color(value: Any) -> str:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return ",".join(str(round(float(c) * 255)) for c in value)
    return "0,0,0"


def _style(fontname: Optional[str]) -> str:
    """B/I/BI/- read off a PDF font name ("TimesNewRomanPS-BoldMT" -> B):
    spelled out, because a model does not reliably parse it from the name."""
    name = (fontname or "").lower()
    bold = any(mark in name for mark in ("bold", "black", "heavy", "semibold", "demi"))
    italic = "italic" in name or "oblique" in name
    return ("B" if bold else "") + ("I" if italic else "") or "-"


def serialize_text_layer(page: Any) -> str:
    """The page's raw text layer as compact text for the prompt: page size,
    one line per word (box, size, font, color, text), one line per rule."""
    words = page.extract_words(extra_attrs=["size", "fontname", "non_stroking_color"])
    lines = [
        f"PAGE width={float(page.width):.1f} height={float(page.height):.1f}",
        "WORDS: x0 top x1 bottom size style font color text   (style: B bold, I italic, BI both, - regular)",
    ]
    lines += [
        f"{w['x0']:.1f} {w['top']:.1f} {w['x1']:.1f} {w['bottom']:.1f} {w['size']:.1f} "
        f"{_style(w.get('fontname'))} {(_normalize_font_name(w.get('fontname')) or '?').replace(' ', '_')} "
        f"{_color(w.get('non_stroking_color'))} {w['text']}"
        for w in words
    ]
    rules = [
        r for r in list(page.lines) + list(page.rects)
        if min(r["x1"] - r["x0"], r["bottom"] - r["top"]) <= _RULE_MAX_THICKNESS_PT
    ]
    lines.append("RULES (drawn lines: underlines, table borders): x0 top x1 bottom")
    lines += [f"{r['x0']:.1f} {r['top']:.1f} {r['x1']:.1f} {r['bottom']:.1f}" for r in rules]
    return "\n".join(lines)


def _text(value: Any) -> Optional[str]:
    """Some models escape control characters inside the tool's JSON twice,
    so a line break arrives as a literal backslash + n."""
    if not isinstance(value, str):
        return None
    return value.replace("\\n", "\n").replace("\\t", "\t")


def _number(value: Any) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _numbers(value: Any) -> Optional[List[float]]:
    if not isinstance(value, list):
        return None
    numbers = [float(v) for v in value if _number(v) is not None]
    return numbers or None


def _bbox(value: Any) -> Optional[tuple]:
    numbers = _numbers(value)
    return tuple(numbers) if numbers and len(numbers) == 4 else None


_MARGIN_KEYS = ("margin_top_pt", "margin_bottom_pt", "margin_left_pt", "margin_right_pt")


# A margin over this share of its page dimension is not a margin: the model
# reported a coordinate (e.g. the last line's bottom) instead of a distance.
_MAX_MARGIN_FRACTION = 0.4


def parse_margins(raw: Any, page_width: float, page_height: float) -> Dict[str, float]:
    """The model's page margins, keeping only values that can be margins:
    non-negative (a negative one crashes python-docx) and under
    _MAX_MARGIN_FRACTION of the page -- a rejected one is reported and left
    unset, instead of squeezing the text area to nothing."""
    if not isinstance(raw, dict):
        return {}
    margins: Dict[str, float] = {}
    for key in _MARGIN_KEYS:
        value = _number(raw.get(key))
        if value is None:
            continue
        limit = _MAX_MARGIN_FRACTION * (page_height if key in ("margin_top_pt", "margin_bottom_pt") else page_width)
        if 0 <= value <= limit:
            margins[key] = round(value, 1)
        else:
            print(f"WARNING: the model's {key} {value:.1f} is not a page margin (a coordinate?) -- ignored")
    return margins


def parse_blocks(raw_blocks: Any, page_index: int) -> List[TemplateBlock]:
    """The tool payload -> TemplateBlocks, skipping malformed entries."""
    if not isinstance(raw_blocks, list):
        return []
    blocks: List[TemplateBlock] = []
    for raw in raw_blocks:
        if not isinstance(raw, dict) or raw.get("type") not in _VALID_BLOCK_TYPES:
            continue
        alignment = raw.get("alignment")
        blocks.append(TemplateBlock(
            type=raw["type"],
            page_index=page_index,
            text=_text(raw.get("text")),
            level=raw.get("level") if isinstance(raw.get("level"), int) else 1,
            # A .docx has no coordinates: a box only sizes a picture.
            bbox=_bbox(raw.get("bbox")) if raw["type"] == "image" else None,
            font_name=_normalize_font_name(raw.get("font_name")) if raw.get("font_name") else None,
            font_size_pt=_number(raw.get("font_size_pt")),
            bold=raw.get("bold") if isinstance(raw.get("bold"), bool) else None,
            italic=raw.get("italic") if isinstance(raw.get("italic"), bool) else None,
            alignment=alignment if alignment in _VALID_ALIGNMENTS else None,
            left_indent_pt=_number(raw.get("left_indent_pt")),
            space_before_pt=_number(raw.get("space_before_pt")),
            line_pitch_pt=_number(raw.get("line_pitch_pt")),
            tab_stops_pt=_numbers(raw.get("tab_stops_pt")),
            trailing_blank_width_pt=_number(raw.get("trailing_blank_width_pt")),
            table_rows=_parse_table_rows(raw.get("table_rows")),
            table_column_widths_pt=_numbers(raw.get("table_column_widths_pt")),
            table_row_heights_pt=_numbers(raw.get("table_row_heights_pt")),
            table_font_size_pt=_number(raw.get("table_font_size_pt")),
            table_border_style=_coerce_border_style(raw.get("table_border_style")),
        ))
    return blocks


class LLMTextBackend:
    def __init__(self, client: Any = None, model: Optional[str] = None):
        if client is None:
            client, resolved_model = build_default_client_and_model()
            model = model or resolved_model
        self._client = client
        self._model = model or "claude-sonnet-5"
        # How much of the page's words made it into the model's blocks, per
        # page -- for --refine-log, like llm_vision's own log.
        self.refine_log: List[Dict[str, Any]] = []

    def analyze_text_layer(self, page: Any, page_index: int) -> Tuple[List[TemplateBlock], Dict[str, float]]:
        """(the page's blocks, its margins {margin_top_pt: ...}) as the model built them."""
        text_layer = serialize_text_layer(page)
        response = self._client.messages.create(
            model=self._model,
            max_tokens=_max_tokens(),
            tools=[_BUILD_TEMPLATE_TOOL],
            tool_choice={"type": "tool", "name": "build_template"},
            messages=[{"role": "user", "content": [{"type": "text", "text": _PROMPT + text_layer}]}],
        )
        _warn_if_truncated(response, "text-layer template")
        blocks: List[TemplateBlock] = []
        margins: Dict[str, float] = {}
        for content in response.content:
            if getattr(content, "type", None) == "tool_use":
                blocks = parse_blocks(content.input.get("blocks", []), page_index)
                margins = parse_margins(content.input.get("page_margins"), float(page.width), float(page.height))
                break
        page_text = " ".join(w["text"] for w in page.extract_words())
        self.refine_log.append({
            "page": page_index,
            "source": "text_layer",
            "text_coverage": compare.similarity(compare.block_text(blocks), page_text),
        })
        return blocks, margins
