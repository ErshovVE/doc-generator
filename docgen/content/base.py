"""
Content-source-agnostic document model.

A ContentBlock knows nothing about python-docx, styling, or rendering -- it
is the "what" (this is a level-2 heading, this is a table with these cells)
that any content source (Wikipedia, Faker/Mimesis, later a real corpus)
produces, and that the builder later turns into a styled .docx. Keeping this
layer independent is what lets the ground-truth layer we add next describe
"paragraph #7 is a table caption" without caring how paragraph #7's text
was generated.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Literal, Optional, Tuple

BlockType = Literal["heading", "paragraph", "table", "image", "list"]


@dataclass
class TableCellContent:
    text: str
    row_span: int = 1
    col_span: int = 1
    is_header: bool = False
    # a cell can hold a small table instead of text (nested_table set) --
    # when set, `text` is ignored by the builder.
    nested_table: Optional[TableContent] = None


@dataclass
class TableContent:
    rows: List[List[TableCellContent]]
    caption: Optional[str] = None
    # Forces docgen/builder.py::_render_table's border pattern to one of
    # "none"/"full"/"horizontal_only" instead of sampling one via
    # StyleSampler -- set by docgen/fill/pipeline.py when the table came
    # from an extracted TemplateBlock with a classified border style; left
    # None (the default) for every table docgen.generate/synthetic_table.py
    # builds from scratch, which keeps today's fully-random behavior.
    border_style: Optional[str] = None
    # Each column's real width (PDF points), from docgen/extract/pdf_layout.py's
    # own extracted column boundaries -- set the same way border_style is,
    # for the same reason: without it, docgen/builder.py had no way to size
    # columns and split the table evenly across all of them regardless of
    # actual content, which could wrap a narrow column's real text across
    # many lines and inflate the whole table's rendered height. None (the
    # default) for every table docgen.generate/synthetic_table.py builds
    # from scratch, which keeps today's even-split behavior there.
    column_widths_pt: Optional[List[float]] = None
    # This table's own modal font size (PDF points) -- see
    # docgen/extract/schema.py's matching field for why a table's real
    # font size (routinely smaller than the surrounding body text) has to
    # be reproduced, not left to the sampler's normal body font size.
    font_size_pt: Optional[float] = None
    # Each row's real minimum height (PDF points) -- see
    # docgen/extract/schema.py's table_row_heights_pt. None keeps the
    # builder's normal auto-height rows.
    row_heights_pt: Optional[List[float]] = None
    # Whether the header row is bold in the source (see docgen/extract/
    # schema.py's table_header_bold); None falls back to the style config.
    header_bold: Optional[bool] = None
    # The source's rule thickness (points); None lets the sampler pick.
    border_width_pt: Optional[float] = None


@dataclass(frozen=True)
class PageGeometry:
    """One source page's paper: what a .docx section needs to reproduce it.
    docgen.builder starts a new section at a source page whose orientation
    or size differs from the page before (a landscape table page inside a
    portrait letter), since Word keeps page geometry per section."""

    orientation: str  # "portrait" | "landscape"
    size_name: str  # a docgen.oxml_extras page size: A4, A3, A5, Letter, Legal
    margins_cm: Tuple[float, float, float, float]  # top, bottom, left, right

    def same_paper(self, other: "PageGeometry") -> bool:
        """Whether both fit one section without a break -- margins alone
        don't force a new section (the first page's margins apply)."""
        return self.orientation == other.orientation and self.size_name == other.size_name


@dataclass
class ImageContent:
    source_url: str
    alt_text: str = ""
    data: Optional[bytes] = None


@dataclass
class ListContent:
    items: List[str]
    ordered: bool = False


@dataclass
class ContentBlock:
    type: BlockType
    text: Optional[str] = None
    level: int = 1
    table: Optional[TableContent] = None
    image: Optional[ImageContent] = None
    list: Optional[ListContent] = None
    # short language code (e.g. "en", "ru") the block's text was generated
    # in -- set by the content source, consumed by docgen/stats.py to break
    # counts down per language. None when a source doesn't know/care (kept
    # optional rather than defaulting to a fake language so stats can
    # report it honestly as "unknown").
    language: Optional[str] = None
    # Real text styling carried over from an extracted TemplateBlock (see
    # docgen/extract/schema.py's matching fields) -- set only by
    # docgen/fill/pipeline.py for a heading/paragraph/list block that came
    # from a real PDF; None for anything docgen.generate builds from
    # scratch. docgen/builder.py::_style_run uses whichever of these are
    # not None instead of sampling that axis from StyleSampler, so a filled
    # document reproduces its source's actual font/size/color/weight
    # rather than a generic fallback.
    font_name: Optional[str] = None
    font_size_pt: Optional[float] = None
    bold: Optional[bool] = None
    italic: Optional[bool] = None
    color_rgb: Optional[Tuple[int, int, int]] = None
    # Same idea, for the two structural facts an extracted form/letter needs
    # that aren't a font axis: "left"/"center"/"right" alignment (None
    # leaves it to StyleSampler, same as today), and the width (points) of
    # a fill-in blank to render as an underlined run of spaces after this
    # block's text (or as the block's whole content, for a standalone blank
    # line with no label) -- see docgen/extract/schema.py's matching fields.
    alignment: Optional[str] = None
    trailing_blank_width_pt: Optional[float] = None
    # Real left-indent (points), for a block indented into the page
    # without being right-aligned/centered -- always None alongside a set
    # `alignment` (docgen/extract/pdf_layout.py::_detect_left_indent never
    # sets both at once).
    left_indent_pt: Optional[float] = None
    # Real vertical gap above this block (points), beyond a normal single-
    # line advance -- see docgen/extract/schema.py's matching field.
    space_before_pt: Optional[float] = None
    # None (default): render in the normal top-to-bottom flow, exactly as
    # today. A non-None value groups this block with every other
    # contiguous block sharing the same non-None column AND the same
    # `page_index` (below) into one borderless multi-column table
    # (docgen/builder.py::_render_column_group) -- the generic mechanism
    # for a source-faithful multi-panel layout (e.g. a two-column
    # certificate) that pdf_layout.py's native extraction doesn't attempt
    # (see the "Known limitations" section of the compare-fill skill): set
    # by docgen/fill/pipeline.py from the extracted TemplateBlock.column,
    # or directly by a hand-built ContentBlock list.
    column: Optional[int] = None
    # Which source page this block came from (docgen/extract/schema.py's
    # TemplateBlock.page_index, carried through by docgen/fill/pipeline.py).
    # Only consulted by the column-grouping check above -- two blocks with
    # the same `column` but different `page_index` must never land in the
    # same layout table (that would silently interleave two pages' panels
    # into one). None for docgen.generate's from-scratch content, which has
    # no page concept; two None values are treated as "same page" so
    # unset-everywhere content keeps today's behavior.
    page_index: Optional[int] = None
    # PDF points from the page's left edge for a right-flush tab stop,
    # when `text` already contains a literal "\t" -- see
    # docgen/extract/schema.py's matching field for why this exists (a
    # same-row label-left/date-or-location-right line pdfplumber's own
    # extraction always sees as two unrelated fragments).
    right_tab_stop_pt: Optional[float] = None
    # Where this block's column starts (PDF points from the page's left
    # edge), for a block pdf_layout.py placed in a side-by-side column --
    # see docgen/extract/schema.py's matching field. Used by
    # docgen/builder.py::_render_column_group to size the layout table.
    column_x0_pt: Optional[float] = None
    # Left tab stops (PDF points from the page's left edge) for the "\t"s
    # in `text` -- see docgen/extract/schema.py's matching field.
    tab_stops_pt: Optional[List[float]] = None
    # For an image block filled from an extracted template: the source
    # picture's (width, height) in points -- the builder inserts the
    # picture (or, with no image bytes, a same-size placeholder) at exactly
    # this size, so the page keeps the source's layout around it.
    image_size_pt: Optional[Tuple[float, float]] = None
    # Exact line height (points) -- see docgen/extract/schema.py's
    # matching field. None keeps the style config's line spacing.
    line_pitch_pt: Optional[float] = None
