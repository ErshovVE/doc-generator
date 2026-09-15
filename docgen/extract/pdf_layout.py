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
from typing import Any, Dict, List

from .schema import TableBorderStyle, TemplateBlock, TemplateTableCell

_MIN_TEXT_LAYER_CHARS = 20
_Y_TOLERANCE_PT = 2.0
_HEADING_SIZE_RATIO = 1.3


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
    return TemplateBlock(
        type="heading" if is_heading else "paragraph",
        page_index=page_index,
        text=text,
        level=1 if is_heading else 1,
        bbox=(x0, top, x1, bottom),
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

    all_words = page.extract_words(extra_attrs=["size", "fontname"])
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
