"""
Native (text-layer) structural extraction from a PDF page, via pdfplumber.

Walks a page in document order -- same "walk, classify each element" shape
as docgen/content/wikipedia.py::_iter_content_tags -- turning words/lines
into heading/paragraph blocks, pdfplumber's own table finder into table
blocks, and page.images into image blocks. This only works for pages that
actually have a text layer; has_text_layer() is how the pipeline decides
whether to fall back to a vision backend instead (see docgen/extract/pipeline.py).
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from .schema import TableBorderStyle, TemplateBlock, TemplateTableCell

_MIN_TEXT_LAYER_CHARS = 20
_Y_TOLERANCE_PT = 2.0
_HEADING_SIZE_RATIO = 1.3

# Substring match against a PDF fontname (already lowercased, subset tag
# stripped) -> the nearest docgen/style.py::DEFAULT_FONTS entry known to
# render/substitute safely in both Word and LibreOffice. Order matters:
# checked top to bottom, first hit wins ("helvetica" before a hypothetical
# "helveticaneue" variant would still match the same entry either way, but
# keep the more specific names first as this list grows).
_FONT_NAME_HINTS: List[Tuple[str, str]] = [
    ("times", "Times New Roman"),
    ("georgia", "Georgia"),
    ("cambria", "Cambria"),
    ("calibri", "Calibri"),
    ("verdana", "Verdana"),
    ("tahoma", "Tahoma"),
    ("consolas", "Courier New"),
    ("courier", "Courier New"),
    ("arial", "Arial"),
    ("helvetica", "Arial"),
]


def _normalize_font_name(raw_fontname: Optional[str]) -> Optional[str]:
    """Map a raw PDF /BaseFont name (often subsetted, e.g. "ABCDEF+Arial-
    BoldMT") to one of docgen/style.py's known-safe font families, or None
    if it doesn't recognizably match any of them -- callers fall back to a
    generic default font rather than writing an arbitrary PDF-internal font
    name into the .docx, which a rendering host may not have installed."""
    if not raw_fontname:
        return None
    name = raw_fontname.split("+", 1)[-1].lower()
    for hint, safe_name in _FONT_NAME_HINTS:
        if hint in name:
            return safe_name
    return None


def _is_italic_fontname(fontname: Optional[str]) -> bool:
    lowered = (fontname or "").lower()
    return "italic" in lowered or "oblique" in lowered


def _channel_to_255(value: float) -> int:
    return max(0, min(255, round(value * 255)))


def _color_from_non_stroking(value: Any) -> Optional[Tuple[int, int, int]]:
    """pdfplumber's `non_stroking_color` char attribute is colorspace-
    dependent: a single float (grayscale), a 3-tuple (RGB), or a 4-tuple
    (CMYK), each channel in 0.0-1.0 -- convert whichever shows up to an
    8-bit RGB triple docx.shared.RGBColor can use directly."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        v = _channel_to_255(value)
        return (v, v, v)
    if len(value) == 1:
        v = _channel_to_255(value[0])
        return (v, v, v)
    if len(value) == 3:
        return tuple(_channel_to_255(c) for c in value)  # type: ignore[return-value]
    if len(value) == 4:
        c, m, y, k = value
        r = _channel_to_255((1 - c) * (1 - k))
        g = _channel_to_255((1 - m) * (1 - k))
        b = _channel_to_255((1 - y) * (1 - k))
        return (r, g, b)
    return None


def _modal(values: List[Any]) -> Optional[Any]:
    present = [v for v in values if v is not None]
    return Counter(present).most_common(1)[0][0] if present else None


def has_text_layer(page: Any) -> bool:
    """True if extract_text() yields a non-trivial amount of real text --
    scanned/photographed pages have no text layer at all, only an image."""
    text = page.extract_text() or ""
    return len(text.strip()) >= _MIN_TEXT_LAYER_CHARS


def _point_in_bbox(x: float, y: float, bbox: tuple) -> bool:
    x0, top, x1, bottom = bbox
    return x0 <= x <= x1 and top <= y <= bottom


def _group_words_into_lines(words: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Cluster words into lines by y-proximity, then left-to-right within a
    line -- pdfplumber gives individual words, not lines, when font metadata
    (needed for the heading heuristic below) is requested."""
    ordered = sorted(words, key=lambda w: (round(w["top"], 1), w["x0"]))
    lines: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_top = None
    for word in ordered:
        if current and current_top is not None and abs(word["top"] - current_top) > _Y_TOLERANCE_PT:
            lines.append(current)
            current = []
        current.append(word)
        current_top = word["top"]
    if current:
        lines.append(current)
    return lines


def _modal_body_size(words: List[Dict[str, Any]]) -> float:
    sizes = Counter(round(w["size"], 1) for w in words)
    return sizes.most_common(1)[0][0] if sizes else 11.0


def _is_heading_line(line: List[Dict[str, Any]], modal_size: float) -> bool:
    """A larger-than-body line is a heading regardless of weight; a bold
    line only counts if it's at least body-sized -- bold alone (without the
    size check) misclassified small bold field labels ("Дата:", "ФИО:"),
    common in real forms/contracts, as headings."""
    max_size = max(w["size"] for w in line)
    is_bold = any("bold" in (w.get("fontname") or "").lower() for w in line)
    return max_size >= modal_size * _HEADING_SIZE_RATIO or (is_bold and max_size >= modal_size)


def _line_to_block(line: List[Dict[str, Any]], page_index: int, modal_size: float) -> TemplateBlock:
    text = " ".join(w["text"] for w in line)
    x0 = min(w["x0"] for w in line)
    x1 = max(w["x1"] for w in line)
    top = min(w["top"] for w in line)
    bottom = max(w["bottom"] for w in line)
    is_heading = _is_heading_line(line, modal_size)
    # Majority vote across the line's words for each style axis, not just
    # the first word's -- a line is occasionally split mid-run (e.g. a bold
    # label followed by a plain value) and the block-level style should
    # reflect how most of the line actually looks.
    font_name = _normalize_font_name(_modal([w.get("fontname") for w in line]))
    size_value = _modal([round(w["size"], 1) for w in line])
    is_italic = any(_is_italic_fontname(w.get("fontname")) for w in line)
    is_bold = any("bold" in (w.get("fontname") or "").lower() for w in line)
    color_rgb = _color_from_non_stroking(_modal([w.get("non_stroking_color") for w in line]))
    return TemplateBlock(
        type="heading" if is_heading else "paragraph",
        page_index=page_index,
        text=text,
        level=1 if is_heading else 1,
        bbox=(x0, top, x1, bottom),
        font_name=font_name,
        font_size_pt=size_value,
        bold=is_bold,
        italic=is_italic,
        color_rgb=color_rgb,
    )


def _classify_table_border_style(page: Any, table: Any) -> TableBorderStyle:
    """Classify a found table's border presence from the page's actual
    vector geometry within the table's bbox, into one of three buckets
    docgen.builder can render (see docgen/builder.py::_render_table):
    "full" (both horizontal and vertical rules present -- a real grid),
    "horizontal_only" (row rules only, no column/side rules -- a common
    "ledger" look), or "none" (neither).

    A table with vertical rules but no horizontal ones is a degenerate
    case not worth a fourth category -- treated as "full" (the closer of
    the two supported bordered looks), since real-world tables essentially
    always have *some* horizontal structure once they have vertical."""
    cropped = page.crop(table.bbox)
    has_vertical = len(cropped.vertical_edges) > 0
    has_horizontal = len(cropped.horizontal_edges) > 0

    if has_horizontal and not has_vertical:
        return "horizontal_only"
    if not has_horizontal and not has_vertical:
        return "none"
    return "full"  # both present, or vertical-only (degenerate, see docstring)


def _table_to_block(table: Any, page_index: int, page: Any) -> TemplateBlock:
    extracted = table.extract() or []
    rows: List[List[TemplateTableCell]] = []
    for row_index, row in enumerate(extracted):
        cells = [TemplateTableCell(text=(cell or ""), is_header=(row_index == 0)) for cell in row]
        rows.append(cells)
    return TemplateBlock(
        type="table",
        page_index=page_index,
        bbox=tuple(table.bbox),
        table_rows=rows,
        table_border_style=_classify_table_border_style(page, table),
    )


def extract_page_blocks(page: Any, page_index: int) -> List[TemplateBlock]:
    """Words -> lines -> paragraph/heading blocks (heading heuristic: a
    line's max font size >= 1.3x the page's modal body size, or bold);
    tables via page.find_tables() (a known limitation: this misfires on
    borderless/whitespace-aligned tables -- accepted for v1, not a retry
    loop); images via page.images. Ordered top-to-bottom by bbox top."""
    tables = page.find_tables()
    table_bboxes = [tuple(t.bbox) for t in tables]

    all_words = page.extract_words(extra_attrs=["size", "fontname", "non_stroking_color"])
    body_words = [
        w for w in all_words
        if not any(_point_in_bbox((w["x0"] + w["x1"]) / 2, (w["top"] + w["bottom"]) / 2, bbox) for bbox in table_bboxes)
    ]
    modal_size = _modal_body_size(body_words)
    lines = _group_words_into_lines(body_words)

    entries: List[tuple] = []  # (top, TemplateBlock)
    for line in lines:
        block = _line_to_block(line, page_index, modal_size)
        entries.append((block.bbox[1], block))
    for table in tables:
        block = _table_to_block(table, page_index, page)
        entries.append((block.bbox[1], block))
    for image in page.images:
        block = TemplateBlock(
            type="image",
            page_index=page_index,
            bbox=(image["x0"], image["top"], image["x1"], image["bottom"]),
        )
        entries.append((block.bbox[1], block))

    entries.sort(key=lambda pair: pair[0])
    return [block for _, block in entries]
