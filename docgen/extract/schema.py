"""
Structural template model -- the output shape of the docgen.extract pipeline.

Deliberately NOT the same dataclasses as docgen/content/base.py::ContentBlock
et al.: those are the *generator's* input contract (consumed by builder.py),
and bolting extractor-only concerns (page index, bbox, classification
confidence) onto them would leak an unrelated concern into every content
source. This module stays dependency-free of docgen.content -- the two
schemas are intentionally parallel, not shared, connected only by using the
same BlockType values and the same FieldSlot.kind vocabulary as
docgen/content/kinds.py::column_kinds.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Tuple

BlockType = Literal["heading", "paragraph", "table", "image", "list"]

# Table border-presence category, set only for type == "table" blocks (see
# docgen/extract/pdf_layout.py::_classify_table_border_style); None for
# every other block type, and also None for a table whose classification
# wasn't attempted (e.g. a vision-backend-produced table).
TableBorderStyle = Literal["none", "full", "horizontal_only"]

BBox = Tuple[float, float, float, float]


@dataclass
class FieldSlot:
    start: int  # char offset into the owning block's/cell's `text`
    end: int
    kind: str  # e.g. "date", "tax_id", "person_name", "free_text"
    raw_text: str
    confidence: float = 1.0  # 1.0 for regex hits, backend-reported for vision-classified spans
    bbox: Optional[BBox] = None  # PDF points, page-local

    def to_dict(self) -> Dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "kind": self.kind,
            "raw_text": self.raw_text,
            "confidence": self.confidence,
            "bbox": list(self.bbox) if self.bbox is not None else None,
        }


@dataclass
class TemplateTableCell:
    text: str
    row_span: int = 1
    col_span: int = 1
    is_header: bool = False
    slots: List[FieldSlot] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "row_span": self.row_span,
            "col_span": self.col_span,
            "is_header": self.is_header,
            "slots": [s.to_dict() for s in self.slots],
        }


@dataclass
class TemplateBlock:
    type: BlockType
    page_index: int
    text: Optional[str] = None
    level: int = 1
    bbox: Optional[BBox] = None
    slots: List[FieldSlot] = field(default_factory=list)  # for heading/paragraph/list
    table_rows: Optional[List[List[TemplateTableCell]]] = None  # for table
    image_alt: Optional[str] = None  # for image (no bytes stored)
    table_border_style: Optional[TableBorderStyle] = None  # for table
    # Real text styling read off the PDF's own glyphs (see
    # docgen/extract/pdf_layout.py::_line_to_block) -- for heading/paragraph/
    # list blocks only, None for table/image. font_name is already normalized
    # to one of docgen/style.py's DEFAULT_FONTS (or None if the source font
    # couldn't be matched to a safe substitute); color_rgb is converted from
    # whatever colorspace the PDF used (grayscale/RGB/CMYK) to 8-bit RGB.
    # Lets docgen.fill reproduce the source document's actual look instead
    # of a generic fallback -- see docgen/style.py::fill_style_config, which
    # a block still falls back to when a given axis wasn't recovered here.
    font_name: Optional[str] = None
    font_size_pt: Optional[float] = None
    bold: Optional[bool] = None
    italic: Optional[bool] = None
    color_rgb: Optional[Tuple[int, int, int]] = None
    # Paragraph alignment inferred from the line's bbox vs. the page's own
    # left/right text margins (see docgen/extract/pdf_layout.py::
    # _detect_alignment) -- "left"/"center"/"right", or None to leave the
    # decision to docgen/style.py's StyleSampler exactly as before (most
    # body text: the heuristic only fires confidently for a clearly
    # indented-and-right-flush block or a clearly-centered short line).
    alignment: Optional[str] = None
    # Width (PDF points) of a fill-in blank -- a thin vector rule
    # (pdfplumber `page.rects`), not text -- immediately after this line on
    # the same row (a real form's "Label: __________"), or the whole width
    # of a standalone blank-only line with no label at all (an empty-text
    # block that exists only to carry this field). See
    # docgen/extract/pdf_layout.py::_collect_blank_bars.
    trailing_blank_width_pt: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type,
            "page_index": self.page_index,
            "text": self.text,
            "level": self.level,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "slots": [s.to_dict() for s in self.slots],
            "table_rows": (
                [[cell.to_dict() for cell in row] for row in self.table_rows]
                if self.table_rows is not None
                else None
            ),
            "image_alt": self.image_alt,
            "table_border_style": self.table_border_style,
            "font_name": self.font_name,
            "font_size_pt": self.font_size_pt,
            "bold": self.bold,
            "italic": self.italic,
            "color_rgb": list(self.color_rgb) if self.color_rgb is not None else None,
            "alignment": self.alignment,
            "trailing_blank_width_pt": self.trailing_blank_width_pt,
        }


@dataclass
class TemplatePage:
    index: int
    width_pt: float
    height_pt: float
    dpi: int
    render_path: Optional[str] = None  # path to the saved PNG, if --save-renders

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "width_pt": self.width_pt,
            "height_pt": self.height_pt,
            "dpi": self.dpi,
            "render_path": self.render_path,
        }


@dataclass
class TemplateDocument:
    source_pdf: str
    pages: List[TemplatePage]
    blocks: List[TemplateBlock]
    extracted_at: str  # ISO timestamp, mirrors stats.py's datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_pdf": self.source_pdf,
            "extracted_at": self.extracted_at,
            "pages": [p.to_dict() for p in self.pages],
            "blocks": [b.to_dict() for b in self.blocks],
        }
