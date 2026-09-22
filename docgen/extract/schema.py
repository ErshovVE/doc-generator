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

# PDF point precision below this is visual noise, not signal -- pdfplumber/
# pdfium routinely hand back coordinates with 10+ decimal digits from
# internal floating-point transforms (e.g. 138.29264000000006), none of
# which represents anything a renderer or a human editing the YAML by hand
# can act on. Rounding to this many decimals in every to_dict() below
# shrinks the serialized YAML meaningfully (fewer digits per number, times
# every bbox/margin/font-size field in the document) without losing
# anything load_template can use.
_PT_DECIMALS = 2


def _round_pt(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value, _PT_DECIMALS)


def _round_bbox(bbox: Optional["BBox"]) -> Optional[List[float]]:
    return None if bbox is None else [round(v, _PT_DECIMALS) for v in bbox]


@dataclass
class FieldSlot:
    start: int  # char offset into the owning block's/cell's `text`
    end: int
    kind: str  # e.g. "date", "tax_id", "person_name", "free_text"
    raw_text: str
    confidence: float = 1.0  # 1.0 for regex hits, backend-reported for vision-classified spans
    bbox: Optional[BBox] = None  # PDF points, page-local

    def to_dict(self) -> Dict[str, Any]:
        # confidence/bbox are omitted at their dataclass defaults (1.0 /
        # None) -- true for essentially every regex-classified slot, which
        # is most of them -- rather than always writing out two more lines
        # per slot that load_template's _slot_from_dict already treats as
        # optional (raw.get(...)) on the way back in.
        out: Dict[str, Any] = {
            "start": self.start,
            "end": self.end,
            "kind": self.kind,
            "raw_text": self.raw_text,
        }
        if self.confidence != 1.0:
            out["confidence"] = self.confidence
        if self.bbox is not None:
            out["bbox"] = _round_bbox(self.bbox)
        return out


@dataclass
class TemplateTableCell:
    text: str
    row_span: int = 1
    col_span: int = 1
    is_header: bool = False
    slots: List[FieldSlot] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        # row_span/col_span/is_header/slots are omitted at their dataclass
        # defaults (1/1/False/[]) -- true for the overwhelming majority of
        # cells in any real table -- same reasoning as FieldSlot.to_dict().
        out: Dict[str, Any] = {"text": self.text}
        if self.row_span != 1:
            out["row_span"] = self.row_span
        if self.col_span != 1:
            out["col_span"] = self.col_span
        if self.is_header:
            out["is_header"] = self.is_header
        if self.slots:
            out["slots"] = [s.to_dict() for s in self.slots]
        return out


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
    # Each column's real width (PDF points), from pdfplumber's own detected
    # column boundaries (see docgen/extract/pdf_layout.py::_table_to_block)
    # -- for table blocks only. Without this, docgen/builder.py had no way
    # to size columns at all and left every table an even n-way split of
    # the page width, which wrapped a narrow column's real content (e.g. a
    # receipt table's "Код" column) across many lines and could inflate
    # the whole table's height enough to spill onto another page.
    table_column_widths_pt: Optional[List[float]] = None  # for table
    # This table's own modal font size (PDF points), separate from the
    # page's general body font_size_pt above -- a real form/receipt
    # routinely sets a table's text noticeably smaller than the
    # surrounding body text (e.g. 6-8pt vs 11-12pt) to cram many narrow
    # columns onto one row. Left unset, docgen/builder.py fell back to
    # the sampler's normal body font size for every table cell, which
    # (combined with the table's real, narrow extracted column widths)
    # wrapped a header cell across roughly twice as many lines as the
    # source needed -- enough extra height, on a real receipt, to spill
    # a table that fit on one page onto two.
    table_font_size_pt: Optional[float] = None  # for table
    # Each row's real height (PDF points), from pdfplumber's own detected
    # row boundaries -- reproduced as a minimum row height in
    # docgen/builder.py. Without it every extracted table's rows came out
    # visibly taller than the source (default cell padding plus Word's own
    # line box), stretching a dense form table well past its real height.
    table_row_heights_pt: Optional[List[float]] = None  # for table
    # Whether the table's first (header) row is set in bold in the source,
    # by majority of its words' fonts -- None when the row has no text.
    # docgen.fill otherwise always bolded it (fill_style_config's
    # header_row_bold), whatever the source looked like.
    table_header_bold: Optional[bool] = None  # for table
    # The table's rule thickness in the source (points, modal over its
    # lines/thin rects) -- a 1pt rule where the source had 0.5pt made every
    # row 0.5pt taller, several points over a table.
    table_border_width_pt: Optional[float] = None  # for table
    # Real text styling read off the PDF's own glyphs (see
    # docgen/extract/pdf_layout.py::_line_to_block) -- for heading/paragraph/
    # list blocks only, None for table/image. font_name is already normalized
    # to a known family (see pdf_layout.py::_FONT_NAME_HINTS: a Word core
    # font, or DejaVu/PT for sources that use those; None if the source font
    # couldn't be matched at all); color_rgb is converted from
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
    # How far (PDF points) this line's own left edge sits past the page's
    # left text margin, when that's real indentation rather than the
    # right/center alignment above -- a form's field labels are routinely
    # indented well into the page without being right-aligned or centered
    # at all (see docgen/extract/pdf_layout.py::_detect_left_indent).
    # Always None when `alignment` is set (the two would just fight).
    left_indent_pt: Optional[float] = None
    # Extra vertical gap (PDF points) above this block, beyond a normal
    # single-line advance -- see docgen/extract/pdf_layout.py's post-sort
    # gap pass in extract_page_blocks. 0 for the page's first block (it
    # sits right at the top margin, which is measured from it). A real form/letter mixes lines that
    # are tightly stacked (no extra gap -- a wrapped multi-line field, an
    # address block) with lines separated by a deliberate blank line (a
    # gap between distinct fields); without this, docgen.fill applied the
    # same fixed spacing everywhere and every document came out visibly
    # more spread out than its source.
    space_before_pt: Optional[float] = None
    # None (default): normal top-to-bottom flow, same as every block
    # extracted today. A non-None value marks which panel/column of a
    # multi-column source page (e.g. a two-panel certificate/diploma) this
    # block belongs to -- docgen/fill/pipeline.py carries it through to
    # ContentBlock.column, and docgen/builder.py groups contiguous blocks
    # that share both a non-None column AND the same page_index into one
    # borderless layout table (see ContentBlock.column's docstring in
    # docgen/content/base.py for the full mechanism). Set by pdf_layout.py's
    # own two-column detection (_assign_side_by_side_columns, together with
    # column_x0_pt below), or by a vision backend / hand-built template.
    column: Optional[int] = None
    # PDF points from the page's left edge where a right-flush tab stop
    # should sit, when this block's `text` already contains a literal
    # "\t" -- set only by docgen/extract/pdf_layout.py's same-row merge
    # (see _merge_same_row_right_aligned_pairs) for a label-left/
    # date-or-location-right line (e.g. a resume's "JSC GREENATOM ...
    # Moscow, Russia"), which pdfplumber's own word/line extraction always
    # sees as two unrelated same-y-band fragments -- left stacked as two
    # separate blocks/paragraphs, each rendered on its own line, breaks
    # both the visual position and (repeated across a whole resume) adds
    # enough extra paragraph lines to spill a one-page source onto two.
    right_tab_stop_pt: Optional[float] = None
    # For a block with `column` set by pdf_layout.py's two-column detection
    # (_assign_side_by_side_columns): the x (PDF points from the page's left
    # edge) where this block's column starts -- lets docgen/builder.py size
    # the layout table's columns like the source's, and makes this block's
    # left_indent_pt relative to its column rather than to the page margin.
    column_x0_pt: Optional[float] = None
    # Left tab stops (PDF points from the page's left edge), one per "\t"
    # docgen/extract/pdf_layout.py::_line_to_block put in `text` for a
    # wide gap before a checkbox option ("Пол:   ☐ Мужской   ☐ Женский")
    # -- keeps each option at its source x instead of packing the row.
    tab_stops_pt: Optional[List[float]] = None
    # Exact line height (points) for a text block -- see pdf_layout.py's
    # vertical layout model: the font-size-based default, the measured
    # pitch of a wrapped paragraph, or the tighter pitch to the next line.
    line_pitch_pt: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        # Every field below is omitted at its dataclass default (usually
        # None, or 1 for `level`) instead of always being written out --
        # e.g. a plain paragraph has no table/image/column data at all, so
        # writing table_rows/image_alt/table_border_style/column etc. as
        # explicit `null`s on every single block (as this used to do) was
        # pure repetition: load_template's _block_from_dict already reads
        # every one of these through raw.get(key, <same default>), so a
        # missing key round-trips identically to an explicit null. Only
        # "type"/"page_index"/"text" are unconditional -- the three fields
        # a block always has something meaningful to say about.
        out: Dict[str, Any] = {
            "type": self.type,
            "page_index": self.page_index,
            "text": self.text,
        }
        if self.level != 1:
            out["level"] = self.level
        if self.bbox is not None:
            out["bbox"] = _round_bbox(self.bbox)
        if self.slots:
            out["slots"] = [s.to_dict() for s in self.slots]
        if self.table_rows is not None:
            out["table_rows"] = [[cell.to_dict() for cell in row] for row in self.table_rows]
        if self.image_alt is not None:
            out["image_alt"] = self.image_alt
        if self.table_border_style is not None:
            out["table_border_style"] = self.table_border_style
        if self.table_column_widths_pt is not None:
            out["table_column_widths_pt"] = [_round_pt(w) for w in self.table_column_widths_pt]
        if self.table_font_size_pt is not None:
            out["table_font_size_pt"] = _round_pt(self.table_font_size_pt)
        if self.table_row_heights_pt is not None:
            out["table_row_heights_pt"] = [_round_pt(h) for h in self.table_row_heights_pt]
        if self.table_header_bold is not None:
            out["table_header_bold"] = self.table_header_bold
        if self.table_border_width_pt is not None:
            out["table_border_width_pt"] = _round_pt(self.table_border_width_pt)
        if self.font_name is not None:
            out["font_name"] = self.font_name
        if self.font_size_pt is not None:
            out["font_size_pt"] = _round_pt(self.font_size_pt)
        if self.bold is not None:
            out["bold"] = self.bold
        if self.italic is not None:
            out["italic"] = self.italic
        if self.color_rgb is not None:
            out["color_rgb"] = list(self.color_rgb)
        if self.alignment is not None:
            out["alignment"] = self.alignment
        if self.trailing_blank_width_pt is not None:
            out["trailing_blank_width_pt"] = _round_pt(self.trailing_blank_width_pt)
        if self.left_indent_pt is not None:
            out["left_indent_pt"] = _round_pt(self.left_indent_pt)
        if self.space_before_pt is not None:
            out["space_before_pt"] = _round_pt(self.space_before_pt)
        if self.column is not None:
            out["column"] = self.column
        if self.right_tab_stop_pt is not None:
            out["right_tab_stop_pt"] = _round_pt(self.right_tab_stop_pt)
        if self.column_x0_pt is not None:
            out["column_x0_pt"] = _round_pt(self.column_x0_pt)
        if self.tab_stops_pt is not None:
            out["tab_stops_pt"] = [_round_pt(x) for x in self.tab_stops_pt]
        if self.line_pitch_pt is not None:
            out["line_pitch_pt"] = round(self.line_pitch_pt, 2)
        return out


PageOrientation = Literal["portrait", "landscape"]


@dataclass
class TemplatePage:
    index: int
    width_pt: float
    height_pt: float
    dpi: int
    render_path: Optional[str] = None  # path to the saved PNG, if --save-renders
    # The page-level facts docgen.fill needs to reproduce a real document's
    # sheet, not just its content -- computed once by docgen/extract/
    # pdf_layout.py::compute_page_geometry, alongside the per-block style
    # fields above. orientation is derived straight from width_pt/height_pt
    # (never None); page_size_name matches a known ISO/US paper size within
    # a small tolerance, or None if this page doesn't correspond to one
    # (e.g. a screenshot padded to an odd size). The four margins are each
    # the gap, in PDF points, between the page edge and the extracted
    # content's own bounding box on that side -- an approximation (real
    # margins can't be recovered exactly from content alone if a page
    # happens to have no content flush against one edge), not a value read
    # from a PDF page-geometry attribute (PDFs don't carry one the way a
    # printer page-setup dialog does).
    orientation: PageOrientation = "portrait"
    page_size_name: Optional[str] = None
    margin_top_pt: Optional[float] = None
    margin_bottom_pt: Optional[float] = None
    margin_left_pt: Optional[float] = None
    margin_right_pt: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        # orientation is always written (even when "portrait", its default)
        # -- unlike the Optional fields below, it's a real computed fact
        # about every page, not a "wasn't detected" placeholder, and
        # _page_from_dict's legacy-YAML fallback treats a *missing* key
        # (only ever true for a pre-orientation YAML) differently from an
        # explicit "portrait", so collapsing the two here would blur that
        # distinction for no real space savings (one short word per page).
        out: Dict[str, Any] = {
            "index": self.index,
            "width_pt": _round_pt(self.width_pt),
            "height_pt": _round_pt(self.height_pt),
            "dpi": self.dpi,
            "orientation": self.orientation,
        }
        if self.render_path is not None:
            out["render_path"] = self.render_path
        if self.page_size_name is not None:
            out["page_size_name"] = self.page_size_name
        if self.margin_top_pt is not None:
            out["margin_top_pt"] = _round_pt(self.margin_top_pt)
        if self.margin_bottom_pt is not None:
            out["margin_bottom_pt"] = _round_pt(self.margin_bottom_pt)
        if self.margin_left_pt is not None:
            out["margin_left_pt"] = _round_pt(self.margin_left_pt)
        if self.margin_right_pt is not None:
            out["margin_right_pt"] = _round_pt(self.margin_right_pt)
        return out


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
