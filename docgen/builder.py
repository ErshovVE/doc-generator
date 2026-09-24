"""
Turns a list[ContentBlock] + a seeded StyleSampler into an actual .docx.

This module owns every python-docx call; nothing upstream (content
sources) or downstream (a future ground-truth/color-marker pass) needs to
know python-docx exists. Swapping python-docx for something else later
means rewriting this file, not the content sources or the style config.
"""
from __future__ import annotations

import io
import math
import random
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.section import WD_SECTION_START
from docx.enum.table import WD_ROW_HEIGHT_RULE
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.image.exceptions import InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph

from .content.base import ContentBlock, PageGeometry, TableCellContent, TableContent
from .estimate import estimate_pages
from .oxml_extras import (
    add_page_number_field,
    add_total_pages_field,
    border_spec,
    configure_page,
    set_cell_margins,
    set_cell_shading,
    set_columns,
    set_page_border,
    set_paragraph_border,
    set_table_borders,
    set_table_indent_zero,
    set_table_width_fixed_dxa,
    set_table_width_full,
)
from .style import StyleSampler


def _style_run(
    run, sampler: StyleSampler, is_heading: bool, level: int = 1, style_override: Optional[ContentBlock] = None
) -> None:
    """Apply run-level styling, preferring whatever `style_override` (the
    source ContentBlock) actually carries -- real font/size/weight/color
    docgen/extract/pdf_layout.py read off a source PDF's glyphs, propagated
    through by docgen/fill/pipeline.py -- over a fresh StyleSampler roll for
    that axis. A block docgen.generate/docgen.samples builds from scratch
    never sets these fields, so every axis there still comes from the
    sampler exactly as before; only extraction-backed axes are overridden,
    one at a time, not all-or-nothing."""
    override = style_override

    run.font.name = (override.font_name if override else None) or (
        sampler.heading_font() if is_heading else sampler.body_font()
    )
    run.font.size = Pt(
        override.font_size_pt if override and override.font_size_pt is not None
        else (sampler.heading_font_size(level) if is_heading else sampler.body_font_size())
    )
    run.font.color.rgb = RGBColor(
        *(override.color_rgb if override and override.color_rgb is not None else sampler.text_color())
    )
    run.font.bold = override.bold if override and override.bold is not None else sampler.is_bold()
    run.font.italic = override.italic if override and override.italic is not None else sampler.is_italic()
    run.font.underline = sampler.is_underline()  # extraction never recovers underline; always sampled


def _style_paragraph_format(
    paragraph,
    sampler: StyleSampler,
    alignment_override: Optional[str] = None,
    left_indent_pt: Optional[float] = None,
    space_before_pt: Optional[float] = None,
    right_tab_stop_pt: Optional[float] = None,
    tab_stops_pt: Optional[List[float]] = None,
    tab_origin_pt: float = 0.0,
    line_pitch_pt: Optional[float] = None,
) -> None:
    pf = paragraph.paragraph_format
    for stop_pt in tab_stops_pt or []:
        # Extracted positions are page x; Word measures tab stops from the
        # text area's left edge (`tab_origin_pt`: the margin, or the
        # block's own column start inside a layout table).
        position = stop_pt - tab_origin_pt
        if position > 0:
            pf.tab_stops.add_tab_stop(Pt(position), alignment=WD_TAB_ALIGNMENT.LEFT)
    if right_tab_stop_pt is not None:
        # Pairs with the literal "\t" docgen/extract/pdf_layout.py's
        # _merge_same_row_right_aligned_pairs already put in this block's
        # text -- without an actual w:tabStop at this position, python-docx
        # still emits a real <w:tab/> for that character (confirmed by
        # inspecting the run XML directly), but Word/LibreOffice then jump
        # to their own DEFAULT tab stop (a fixed, evenly-spaced grid),
        # landing nowhere near the source's real right-aligned position.
        # Page x -> offset from the text area's left edge, like tab_stops_pt
        # below: passing the page x straight through put the right-flush
        # text a whole left margin past its source position (at the page
        # edge, for a typical margin).
        pf.tab_stops.add_tab_stop(Pt(right_tab_stop_pt - tab_origin_pt), alignment=WD_TAB_ALIGNMENT.RIGHT)
    if alignment_override is None and left_indent_pt is not None:
        # A real extracted left-indent (docgen/extract/pdf_layout.py::
        # _detect_left_indent) means "left-aligned but indented", not "no
        # alignment preference" -- letting the line below fall through to
        # sampler.alignment()'s random roll would routinely pick
        # center/right/justify, which fights the indent and produces a
        # visibly broken position (e.g. a form's "от"/"адрес регистрации"
        # field labels sliding off to one side instead of staying put).
        alignment_override = "left"
    pf.alignment = getattr(WD_ALIGN_PARAGRAPH, alignment_override.upper() if alignment_override else sampler.alignment())
    if left_indent_pt is not None:
        pf.left_indent = Pt(left_indent_pt)
    pf.first_line_indent = Cm(sampler.first_line_indent_cm())
    if space_before_pt is not None:
        # A real extracted gap (docgen/extract/pdf_layout.py::
        # _assign_space_before) -- 0 for a tightly-stacked line (a wrapped
        # field, an address block), the real gap size for a deliberate
        # blank-line separator between fields. space_after is forced to 0
        # alongside it so the two don't stack into double spacing (the
        # sampler's own fixed values would otherwise still apply on top).
        pf.space_before = Pt(space_before_pt)
        pf.space_after = Pt(0)
        # Line spacing forced to single too, for the same reason: this gap
        # was measured against the source PDF's own single-spaced lines
        # (pdfplumber has no concept of a Word "line spacing multiple").
        # Leaving the sampler's own multiple (docgen.fill always fixes it
        # at 1.15, see fill_style_config) in place here would inflate
        # every one of THIS line's own height by ~15% on top of an
        # already-correct gap -- individually invisible, but compounding
        # across every extracted line in a real multi-field form was
        # enough extra height to spill a one-page source onto two pages.
        pf.line_spacing = 1.0
    else:
        pf.space_before = Pt(sampler.space_before_pt())
        pf.space_after = Pt(sampler.space_after_pt())
        pf.line_spacing = sampler.line_spacing()
    if line_pitch_pt is not None:
        # An extracted exact line height (docgen/extract/pdf_layout.py's
        # vertical layout model): a Length makes python-docx write
        # w:lineRule="exact", so line positions don't depend on the
        # rendering font's own metrics.
        pf.line_spacing = Pt(line_pitch_pt)


# PDF points per character of a fill-in-the-blank run, at a nominal
# font_size_pt -- used to size the run's char count when a block carries no
# font_size_pt of its own (e.g. a standalone blank-only line -- see
# docgen/extract/pdf_layout.py::_collect_blank_bars). Roughly half the
# font's point size, the usual rule of thumb for a glyph's advance width in
# a serif/sans body font.
_BLANK_RUN_PT_PER_CHAR_AT_11PT = 5.5
_DEFAULT_BLANK_FONT_SIZE_PT = 11.0


def _add_trailing_blank_run(paragraph, block: ContentBlock, sampler: StyleSampler) -> None:
    """Render an extracted fill-in-the-blank underline (block.trailing_
    blank_width_pt -- a vector rule in the source PDF, not text) as a run
    of literal underscore characters, roughly as wide as the original
    rule. NOT an underlined run of spaces (the previous approach): real MS
    Word does not print/export underline decoration on trailing
    whitespace-only runs at the end of a paragraph -- confirmed by
    actually opening a generated .docx in Word (docx2pdf) rather than
    trusting the mammoth-based preview, which renders trailing-space
    underline fine in a browser and so never surfaced the gap. Literal
    underscore glyphs are visible characters, not a decoration, so they
    render identically in Word, LibreOffice, and any HTML/CSS preview.
    Exact character-width matching a PDF's true glyph metrics isn't the
    goal -- a close visual approximation of "there's blank space to write
    in here" is."""
    size = block.font_size_pt or _DEFAULT_BLANK_FONT_SIZE_PT
    pt_per_char = _BLANK_RUN_PT_PER_CHAR_AT_11PT * (size / _DEFAULT_BLANK_FONT_SIZE_PT)
    # floor, not round-to-nearest: a standalone continuation blank's
    # trailing_blank_width_pt is routinely sized to exactly the space left
    # on the line after block.left_indent_pt (see pdf_layout.py's
    # standalone-blank handling), with zero slack for rounding up. Rounding
    # to the nearest char could overshoot the real available width by a
    # fraction of a character, which is enough for the run to wrap and
    # leave a single stray underscore on its own unindented line -- a real,
    # visible artifact, not just an approximation error to ignore.
    chars = max(3, math.floor(block.trailing_blank_width_pt / pt_per_char))
    prefix = " " if block.text else ""
    run = paragraph.add_run(prefix + "_" * chars)
    _style_run(run, sampler, is_heading=False, style_override=block)
    run.font.underline = False  # the underscores themselves are the blank; no decoration needed


def _maybe_add_paragraph_border(paragraph, sampler: StyleSampler) -> None:
    if sampler.should_have_paragraph_border():
        spec = border_spec(sampler.border_style(), sampler.border_width_pt(), sampler.border_color())
        set_paragraph_border(paragraph, spec)


_RULE_WIDTH_PT = 0.5


def _add_rule_block(container, block: ContentBlock, styles_doc: DocumentObject) -> None:
    """A standalone fill-in rule from an extracted template (an empty-text
    block with only a blank width): drawn as a 1pt-tall paragraph with a
    bottom border spanning the rule's own x-range. As a line of "_" glyphs
    it took a full text line of height, and every such rule (a table drawn
    with row rules only has one per row) added ~8pt of drift below it."""
    paragraph = container.add_paragraph()
    pf = paragraph.paragraph_format
    pf.space_before = Pt(block.space_before_pt or 0.0)
    pf.space_after = Pt(0)
    pf.line_spacing = Pt(1)
    pf.first_line_indent = Pt(0)
    left_indent = block.left_indent_pt or 0.0
    pf.left_indent = Pt(left_indent)
    if block.column_x0_pt is None:
        section = styles_doc.sections[-1]
        text_width = section.page_width.pt - section.left_margin.pt - section.right_margin.pt
        pf.right_indent = Pt(max(0.0, text_width - left_indent - block.trailing_blank_width_pt))
    set_paragraph_border(paragraph, border_spec("single", _RULE_WIDTH_PT, (0, 0, 0)), sides=("bottom",))


def _add_text_block(
    container, block: ContentBlock, sampler: StyleSampler, styles_doc: DocumentObject
) -> None:
    if not block.text and not block.trailing_blank_width_pt:
        return
    if not block.text and block.page_index is not None:
        _add_rule_block(container, block, styles_doc)
        return
    paragraph = container.add_paragraph()
    is_heading = block.type == "heading"
    if block.text:
        if is_heading and sampler.should_use_named_heading_style():
            # python-docx's built-in "Heading N" styles exist on every Document()
            # by default (Heading 1..9). Assigning one gives the paragraph real
            # semantic outline-level metadata (Word's Navigation pane, a live
            # TOC field if one were ever added, screen readers, tools like
            # pandoc/mammoth that map HTML headings from paragraph *styles* --
            # not from direct formatting) without changing how it looks: the
            # direct run formatting below still overrides size/color/bold/etc.
            # Not applied unconditionally -- see named_heading_style_probability
            # in docgen/style.py for why the "manually formatted heading" look
            # is kept as deliberate variety, not replaced outright. `styles_doc`
            # (always the top-level Document, even when `container` is a table
            # cell from a column-grouped block -- see _render_column_group)
            # because a _Cell has no `.styles` of its own to look this up on.
            paragraph.style = styles_doc.styles[f"Heading {max(1, min(block.level, 9))}"]
        run = paragraph.add_run(block.text)
        _style_run(run, sampler, is_heading=is_heading, level=block.level, style_override=block)
    if block.trailing_blank_width_pt:
        _add_trailing_blank_run(paragraph, block, sampler)
    _style_paragraph_format(
        paragraph, sampler, alignment_override=block.alignment, left_indent_pt=block.left_indent_pt,
        space_before_pt=block.space_before_pt, right_tab_stop_pt=block.right_tab_stop_pt,
        tab_stops_pt=block.tab_stops_pt,
        tab_origin_pt=block.column_x0_pt if block.column_x0_pt is not None else styles_doc.sections[-1].left_margin.pt,
        line_pitch_pt=block.line_pitch_pt,
    )
    _maybe_add_paragraph_border(paragraph, sampler)


def _add_list_block(
    container, block: ContentBlock, sampler: StyleSampler, styles_doc: DocumentObject
) -> None:
    list_content = block.list
    if not list_content or not list_content.items:
        return
    style_name = "List Number" if list_content.ordered else "List Bullet"
    for item in list_content.items:
        paragraph = container.add_paragraph(style=style_name)
        run = paragraph.add_run(item)
        _style_run(run, sampler, is_heading=False, style_override=block)


Placement = Tuple[int, int, int, int, TableCellContent]


def _layout_table_grid(table_content: TableContent) -> Tuple[int, int, List[Placement]]:
    """Resolve HTML-style row/colspans into a dense occupancy grid.

    Returns (n_rows, n_cols, placements), where each placement is
    (row, col, row_span, col_span, cell) for the cell that *originates*
    a (possibly 1x1) span -- i.e. exactly what docx_table.cell(row, col)
    .merge(docx_table.cell(row+row_span-1, col+col_span-1)) expects.
    """
    rows = table_content.rows
    occupied: Dict[Tuple[int, int], bool] = {}
    placements: List[Placement] = []
    max_col = 0

    for r, row_cells in enumerate(rows):
        c = 0
        for cell in row_cells:
            while occupied.get((r, c)):
                c += 1
            # Clamped to the rows that actually exist -- a malformed source
            # (e.g. Wikipedia HTML with rowspan past the table's end) would
            # otherwise make _render_table's merge() index a missing row.
            row_span = max(1, min(cell.row_span, len(rows) - r))
            col_span = max(1, cell.col_span)
            for dr in range(row_span):
                for dc in range(col_span):
                    occupied[(r + dr, c + dc)] = True
            placements.append((r, c, row_span, col_span, cell))
            max_col = max(max_col, c + col_span)
            c += col_span

    n_rows = len(rows)
    return n_rows, max_col, placements


def _render_table(container, table_content: TableContent, sampler: StyleSampler):
    """Render `table_content` into `container`, which is either a Document
    (top-level table) or a _Cell (a cell whose own content is itself a
    table, when a content source ever sets TableCellContent.nested_table)
    -- both expose `.add_table(rows, cols)`, so the same code renders
    either."""
    n_rows, n_cols, placements = _layout_table_grid(table_content)
    if n_rows == 0 or n_cols == 0:
        return None

    docx_table = container.add_table(rows=n_rows, cols=n_cols)
    column_widths_pt = table_content.column_widths_pt
    has_real_column_widths = column_widths_pt is not None and len(column_widths_pt) == n_cols
    if has_real_column_widths:
        # docx_table.add_table() always splits w:tblGrid evenly across
        # n_cols, then leaves auto-fit on -- Word/LibreOffice re-derive
        # each column's actual width from cell CONTENT at that point,
        # ignoring the real extracted proportions entirely. A narrow
        # source column (e.g. a receipt table's "Код" column) came out the
        # same width as every other column, wrapping its real text across
        # many lines and inflating the whole table's height. autofit=False
        # (w:tblLayout type="fixed") makes both gridCol and each cell's own
        # width below actually stick -- but only paired with an ABSOLUTE
        # table width (set_table_width_fixed_dxa), never
        # set_table_width_full's percent-of-container width: that
        # combination is exactly the case Word and LibreOffice don't agree
        # on, and LibreOffice was confirmed to silently fall back to an
        # even split despite the real widths being correctly written.
        docx_table.autofit = False
        for i, width_pt in enumerate(column_widths_pt):
            docx_table.columns[i].width = Pt(width_pt)
        set_table_width_fixed_dxa(docx_table, sum(column_widths_pt))
    else:
        set_table_width_full(docx_table)
    padding_cm = sampler.cell_padding_cm()
    # An extracted table's real row heights (docgen/extract/pdf_layout.py::
    # _table_row_heights_pt) are reproduced as each row's MINIMUM height
    # ("at least", not "exact": a filled value longer than the source's can
    # still wrap and grow its row instead of being clipped), with no
    # vertical cell padding on top -- the measured height already includes
    # the source's own padding, and the sampler's padding plus Word's line
    # box made every extracted row visibly taller than the source.
    row_heights_pt = table_content.row_heights_pt
    has_real_row_heights = row_heights_pt is not None and len(row_heights_pt) == n_rows
    if has_real_row_heights:
        for docx_row, height_pt in zip(docx_table.rows, row_heights_pt):
            docx_row.height = Pt(height_pt)
            docx_row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
    vertical_padding_cm = 0.0 if has_real_row_heights else padding_cm

    for r, c, row_span, col_span, cell_content in placements:
        start = docx_table.cell(r, c)
        target = start if (row_span == 1 and col_span == 1) else start.merge(
            docx_table.cell(r + row_span - 1, c + col_span - 1)
        )
        if has_real_column_widths and row_span == 1 and col_span == 1:
            # table.columns[i].width only ever touches w:tblGrid -- each
            # cell's own w:tcW (what a merged/unmerged cell actually
            # renders at) still defaults to add_table()'s original even
            # split unless set here too. Skipped for a merged cell: its
            # real width is the sum of the grid columns it spans, which
            # gridCol already expresses on its own.
            target.width = Pt(column_widths_pt[c])
        set_cell_margins(target, vertical_padding_cm, vertical_padding_cm, padding_cm, padding_cm)

        if cell_content.nested_table is not None:
            _render_table(target, cell_content.nested_table, sampler)
        else:
            target.text = cell_content.text
            if target.paragraphs:
                cell_paragraph = target.paragraphs[0]
                cell_paragraph.alignment = getattr(WD_ALIGN_PARAGRAPH, sampler.cell_alignment())
                # Word's default "Normal" style (space_after ~8-10pt,
                # line_spacing ~1.08) otherwise applies unmodified inside a
                # table cell -- every other paragraph in the document goes
                # through _style_paragraph_format, but a cell's paragraph
                # never did, so a table's rows came out visibly looser than
                # the tight, no-gap look a real form/receipt table actually
                # uses. Cells don't get first-line-indent or a page-level
                # space_before override (neither means anything inside a
                # cell); just kill the two spacing axes that visibly showed.
                cell_pf = cell_paragraph.paragraph_format
                cell_pf.space_before = Pt(0)
                cell_pf.space_after = Pt(0)
                # Forced to single for an extracted table (has_real_column_widths)
                # for the same reason docgen/builder.py's own
                # _style_paragraph_format forces it for a paragraph with a
                # real extracted space_before_pt: this table's real
                # column widths (pdfplumber's own measurement) routinely
                # force a header cell to wrap across several lines, and
                # each of those lines picking up the sampler's own 1.15x
                # multiple (fill_style_config's fixed value) on top of an
                # already-tight source column compounds across every
                # wrapped line in every cell -- confirmed on a real
                # receipt table where this alone was enough extra height
                # to push a table that fit on one page onto two.
                cell_pf.line_spacing = 1.0 if has_real_column_widths else sampler.line_spacing()
            if target.paragraphs and target.paragraphs[0].runs:
                run = target.paragraphs[0].runs[0]
                # This table's own real, extracted font size (routinely
                # smaller than the surrounding body text -- see
                # ContentBlock.TableContent.font_size_pt's docstring)
                # overrides the sampler's normal body size the same way
                # _style_run already prefers any other extracted style
                # axis; every other field is left for the sampler to
                # roll, same as before.
                style_override = (
                    ContentBlock(type="paragraph", font_size_pt=table_content.font_size_pt)
                    if table_content.font_size_pt is not None
                    else None
                )
                _style_run(run, sampler, is_heading=False, style_override=style_override)
                if cell_content.is_header:
                    # The source's own header weight when extraction read
                    # it; otherwise the style config's choice, as before.
                    if table_content.header_bold is not None:
                        run.font.bold = table_content.header_bold
                    elif sampler.config.table.header_row_bold:
                        run.font.bold = True

        shade = None
        if cell_content.is_header and sampler.header_row_should_shade():
            shade = sampler.cell_shading_color()
        elif sampler.cell_should_shade():
            shade = sampler.cell_shading_color()
        if shade is not None:
            set_cell_shading(target, shade)

    if table_content.border_style is not None:
        # An extracted template already knows the source table's real
        # border pattern (docgen/extract/pdf_layout.py::_classify_table_border_style)
        # -- reproduce that pattern exactly instead of sampling one, and
        # skip the named-Word-style path entirely: a named style bakes in
        # its own borders/banding, which would fight a forced side pattern.
        # Line color is still sampled; thickness is the source's when
        # extraction measured it (table_border_width_pt).
        border_width = sampler.border_width_pt()
        if table_content.border_width_pt is not None:
            border_width = table_content.border_width_pt
        spec = border_spec(sampler.border_style(), border_width, sampler.border_color())
        if table_content.border_style == "full":
            set_table_borders(docx_table, top=spec, bottom=spec, left=spec, right=spec, insideH=spec, insideV=spec)
        elif table_content.border_style == "horizontal_only":
            set_table_borders(docx_table, top=spec, bottom=spec, insideH=spec, left=None, right=None, insideV=None)
        else:  # "none", or any unrecognized value -- fail safe to borderless
            set_table_borders(docx_table, top=None, bottom=None, left=None, right=None, insideH=None, insideV=None)
        if has_real_row_heights and table_content.border_style in ("full", "horizontal_only"):
            # The measured heights run from rule center to rule center, but
            # LibreOffice lays each row out at trHeight PLUS the rule width
            # (the rules are drawn inside the row), so every ruled row came
            # out one rule too tall -- take it back off.
            for docx_row, height_pt in zip(docx_table.rows, row_heights_pt):
                docx_row.height = Pt(max(1.0, height_pt - border_width))
    elif sampler.table_should_use_named_style():
        # A named style (Word's Table Styles gallery) already bakes in its
        # own borders/banding -- setting manual w:tblBorders on top of it
        # would just fight the style, so this is the default look and the
        # manual per-side border logic below is a distinct, secondary one.
        docx_table.style = sampler.table_style_name()
    elif sampler.table_has_borders():
        spec = border_spec(sampler.border_style(), sampler.border_width_pt(), sampler.border_color())
        set_table_borders(docx_table, top=spec, bottom=spec, left=spec, right=spec, insideH=spec, insideV=spec)
    else:
        set_table_borders(docx_table, top=None, bottom=None, left=None, right=None, insideH=None, insideV=None)

    return docx_table


def _add_table_block(
    container, block: ContentBlock, sampler: StyleSampler, styles_doc: DocumentObject
) -> None:
    table_content = block.table
    if table_content is None or not table_content.rows:
        return

    if block.space_before_pt:
        # A table can't carry paragraph spacing itself, so the source's
        # real gap above it (docgen.extract's space_before_pt) becomes an
        # empty paragraph of exactly that height -- without it an extracted
        # table sat flush against the block above.
        spacer = container.add_paragraph()
        spacer.paragraph_format.space_before = Pt(0)
        spacer.paragraph_format.space_after = Pt(0)
        spacer.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        spacer.paragraph_format.line_spacing = Pt(max(1.0, block.space_before_pt))

    if table_content.caption:
        caption_paragraph = container.add_paragraph()
        caption_run = caption_paragraph.add_run(table_content.caption)
        caption_run.italic = True
        caption_run.font.size = Pt(max(8, sampler.body_font_size() - 1))

    _render_table(container, table_content, sampler)
    # Breathing room so the next block doesn't hug the table (and so two
    # consecutive tables don't fuse into one in Word). For an extracted
    # table (border_style set by docgen.extract) the source's real spacing
    # already comes from the next block's space_before_pt, so the spacer is
    # collapsed to a hairline instead of adding a full empty line of height.
    spacer = container.add_paragraph()
    if table_content.border_style is not None:
        spacer.paragraph_format.space_before = Pt(0)
        spacer.paragraph_format.space_after = Pt(0)
        spacer.paragraph_format.line_spacing = Pt(1)


# Placeholder picture for an extracted image block with no bytes: light
# grey with a slightly darker frame, rendered at this many pixels per point.
_PLACEHOLDER_PX_PER_PT = 2
_PLACEHOLDER_FILL = (235, 235, 235)
_PLACEHOLDER_FRAME = (200, 200, 200)


def _placeholder_png(width_pt: float, height_pt: float) -> bytes:
    from PIL import Image, ImageDraw

    width_px = max(2, round(width_pt * _PLACEHOLDER_PX_PER_PT))
    height_px = max(2, round(height_pt * _PLACEHOLDER_PX_PER_PT))
    image = Image.new("RGB", (width_px, height_px), _PLACEHOLDER_FILL)
    ImageDraw.Draw(image).rectangle([0, 0, width_px - 1, height_px - 1], outline=_PLACEHOLDER_FRAME, width=2)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _add_image_block(
    container, block: ContentBlock, sampler: StyleSampler, styles_doc: DocumentObject
) -> None:
    if block.image is None:
        return
    size_pt = block.image_size_pt
    data = block.image.data
    if not data:
        if size_pt is None:
            return
        # An extracted picture whose bytes were never stored: skipping it
        # used to pull everything below it up by the picture's height (a
        # letterhead logo's ~70pt on the letter sample). A same-size
        # placeholder keeps the page's layout.
        data = _placeholder_png(*size_pt)
    if size_pt is None and not sampler.should_insert_image():
        return
    # Run-based insertion (not Document.add_picture, which only exists on
    # Document, not on a table _Cell -- see _render_column_group) works
    # identically for both, so the same code path handles a top-level image
    # and one inside a column-grouped layout cell.
    paragraph = container.add_paragraph()
    try:
        run = paragraph.add_run()
        if size_pt is not None:
            run.add_picture(io.BytesIO(data), width=Pt(size_pt[0]), height=Pt(size_pt[1]))
        else:
            run.add_picture(io.BytesIO(data), width=Cm(sampler.image_width_cm()))
    except (InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError):
        # A source can hand us bytes that pass its own check (Content-Type
        # header for Wikipedia, file extension for local_images.py) but
        # aren't actually a decodable image -- skip this one block rather
        # than losing an entire batch generation run to it.
        return
    if size_pt is None:
        paragraph.alignment = getattr(WD_ALIGN_PARAGRAPH, sampler.image_alignment())
        return
    # Extracted picture: the source's own position and gap above.
    _style_paragraph_format(
        paragraph, sampler, alignment_override=block.alignment, left_indent_pt=block.left_indent_pt,
        space_before_pt=block.space_before_pt,
    )
    paragraph.paragraph_format.first_line_indent = Pt(0)


_DISPATCH = {
    "heading": _add_text_block,
    "paragraph": _add_text_block,
    "table": _add_table_block,
    "image": _add_image_block,
    "list": _add_list_block,
}


def _column_group_widths_pt(doc: DocumentObject, group: List[ContentBlock], n_cols: int) -> Optional[List[float]]:
    """Each layout column's width (points) from the group's extracted
    column start positions and the current section's text area, or None
    when the blocks don't carry them (a hand-built/vision template) or they
    don't describe n_cols increasing columns inside the text area."""
    starts: Dict[int, float] = {}
    for block in group:
        if block.column is not None and block.column_x0_pt is not None:
            starts[block.column] = min(starts.get(block.column, block.column_x0_pt), block.column_x0_pt)
    if sorted(starts) != list(range(n_cols)):
        return None
    section = doc.sections[-1]
    text_left = section.left_margin.pt
    text_right = section.page_width.pt - section.right_margin.pt
    # Column 0 always starts at the text area's left edge (the table's own
    # left edge), whatever x the source measured for it.
    edges = [text_left] + [starts[i] for i in range(1, n_cols)] + [text_right]
    widths = [round(edges[i + 1] - edges[i], 1) for i in range(n_cols)]
    if any(width <= 0 for width in widths):
        return None
    return widths


def _render_column_group(doc: DocumentObject, group: List[ContentBlock], sampler: StyleSampler) -> None:
    """Renders a run of contiguous blocks that share a non-None `column`
    (and the same page_index -- see build_docx's caller) into one
    borderless multi-column table -- the generic, source-agnostic
    mechanism for a faithful multi-panel layout (e.g. a two-column
    certificate) that pdf_layout.py's native extraction doesn't attempt
    (see compare-fill's "Known limitations"). Each column's blocks render
    in their original order via the same _DISPATCH handlers used for the
    normal top-to-bottom flow, just targeting a table cell instead of the
    document body."""
    n_cols = max((b.column or 0) for b in group) + 1
    table = doc.add_table(rows=1, cols=n_cols)
    set_table_borders(table, top=None, bottom=None, left=None, right=None, insideH=None, insideV=None)
    cells = table.rows[0].cells
    column_widths_pt = _column_group_widths_pt(doc, group, n_cols)
    if column_widths_pt is None:
        set_table_width_full(table)
    else:
        # Real column boundaries from extraction (ContentBlock.column_x0_pt):
        # fixed widths plus zero cell margins, so each column's text starts
        # exactly at its source x and the blocks' left indents (already
        # re-based on their own column by pdf_layout.py) line up.
        table.autofit = False
        for index, width_pt in enumerate(column_widths_pt):
            table.columns[index].width = Pt(width_pt)
            cells[index].width = Pt(width_pt)
            set_cell_margins(cells[index], 0.0, 0.0, 0.0, 0.0)
        set_table_width_fixed_dxa(table, sum(column_widths_pt))
        set_table_indent_zero(table)
    for cell in cells:
        # Every python-docx table cell starts with one empty paragraph;
        # drop it so a cell's first real block isn't preceded by a blank
        # line.
        empty_paragraph = cell.paragraphs[0]._element
        empty_paragraph.getparent().remove(empty_paragraph)

    for block in group:
        handler = _DISPATCH.get(block.type)
        if handler:
            handler(cells[block.column or 0], block, sampler, doc)

    for cell in cells:
        # A table cell must keep at least one paragraph -- restore an empty
        # one for any column index in [0, n_cols) that no block targeted
        # (e.g. a 3-panel table where the group only used columns 0 and 2).
        if not cell.paragraphs:
            cell.add_paragraph()

    spacer = doc.add_paragraph()  # breathing room so the next block doesn't hug the layout table
    if column_widths_pt is not None:
        # Extracted layout: the next block's own space_before_pt already
        # carries the source's real gap -- keep the spacer to a hairline.
        spacer.paragraph_format.space_before = Pt(0)
        spacer.paragraph_format.space_after = Pt(0)
        spacer.paragraph_format.line_spacing = Pt(1)


def _configure_section_page(section, sampler: StyleSampler) -> None:
    """Everything about a section's page geometry -- reused for the
    document's first section and for every section a mid-document section
    break starts, so a new section gets its own independently-sampled
    orientation/size/margins/border/columns rather than inheriting the
    previous section's."""
    configure_page(section, sampler.page_size(), sampler.page_orientation())
    section.left_margin = Cm(sampler.margin_left_cm())
    section.right_margin = Cm(sampler.margin_right_cm())
    section.top_margin = Cm(sampler.margin_top_cm())
    section.bottom_margin = Cm(sampler.margin_bottom_cm())

    if sampler.should_have_page_border():
        spec = border_spec(sampler.border_style(), sampler.border_width_pt(), sampler.border_color())
        set_page_border(section, spec)

    column_count = sampler.column_count()
    if column_count > 1:
        set_columns(section, column_count)


# Window a seeded header/footer date is drawn from -- fixed, not relative
# to today, so the same seed renders the same date on any day.
_DOCUMENT_DATE_START = date(2015, 1, 1)
_DOCUMENT_DATE_SPAN_DAYS = 365 * 10


def _document_date(sampler: StyleSampler) -> date:
    """The date a header/footer prints. With a seed it's derived from
    that seed alone -- via its own Random, not sampler.rng, so drawing it
    doesn't shift every later style decision -- making a seeded document
    byte-for-byte reproducible regardless of when it's generated (it used
    to embed date.today()). Unseeded runs keep today's date."""
    if sampler.seed is None:
        return date.today()
    offset = random.Random(f"docgen-document-date-{sampler.seed}").randrange(_DOCUMENT_DATE_SPAN_DAYS)
    return _DOCUMENT_DATE_START + timedelta(days=offset)


def _configure_header_footer(doc: DocumentObject, section, title: str, sampler: StyleSampler) -> None:
    """Note: python-docx's add_section() strips the new section's own
    header/footer references so it "inherits" the prior section's by
    default (see docx.oxml.document.CT_Body.add_section_break) -- writing
    to section.header/.footer without first unlinking would silently
    overwrite the *previous* section's header/footer instead of giving
    this section its own, since both then resolve to the same underlying
    part. is_linked_to_previous = False forces a fresh, independent
    definition for this section before anything is written to it; it's a
    no-op for the document's first section, which already owns its own."""
    today = _document_date(sampler).isoformat()

    if sampler.should_have_header():
        section.header.is_linked_to_previous = False
        header_paragraph = section.header.paragraphs[0]
        header_paragraph.alignment = getattr(WD_ALIGN_PARAGRAPH, sampler.alignment())
        kind = sampler.header_content_kind()
        if kind == "date":
            header_paragraph.text = today
        elif kind == "title_and_date":
            header_paragraph.text = f"{title} — {today}"
        else:  # "title"
            header_paragraph.text = title

    if sampler.should_have_footer():
        section.footer.is_linked_to_previous = False
        footer_paragraph = section.footer.paragraphs[0]
        footer_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        kind = sampler.footer_content_kind()
        if kind == "page_of_total":
            footer_paragraph.add_run("Page ")
            add_page_number_field(footer_paragraph)
            footer_paragraph.add_run(" of ")
            add_total_pages_field(footer_paragraph)
        elif kind == "page_and_date":
            add_page_number_field(footer_paragraph)
            footer_paragraph.add_run(f" — {today}")
        else:  # "page_number"
            add_page_number_field(footer_paragraph)


def _add_toc(doc: DocumentObject, blocks: List[ContentBlock], sampler: StyleSampler) -> None:
    """A static table of contents built from the headings we already know
    about, not a live Word TOC field: a real TOC field renders blank until
    something (Word on open, or LibreOffice) actually computes it, which
    isn't guaranteed in a docx->PDF conversion pipeline -- for training
    data the page needs to show real-looking content the moment it's
    rendered, not after a manual "update fields" step. Page numbers are
    therefore estimates (docgen/estimate.py), not authoritative."""
    headings = [(i, b) for i, b in enumerate(blocks) if b.type == "heading" and b.text and b.level <= 3]
    if len(headings) < 2:
        return

    title_paragraph = doc.add_paragraph()
    title_run = title_paragraph.add_run("Contents")
    _style_run(title_run, sampler, is_heading=True, level=1)
    title_run.bold = True

    for index, heading in headings:
        page_guess = max(1, round(estimate_pages(blocks[:index])) + 1)
        entry = doc.add_paragraph()
        entry.paragraph_format.left_indent = Cm(0.6 * (heading.level - 1))
        entry.paragraph_format.tab_stops.add_tab_stop(Cm(16), alignment=WD_TAB_ALIGNMENT.RIGHT, leader=WD_TAB_LEADER.DOTS)
        run = entry.add_run(f"{heading.text}\t{page_guess}")
        _style_run(run, sampler, is_heading=False)

    doc.add_page_break()


def _body_content_elements(doc: DocumentObject) -> list:
    return [child for child in doc.element.body if child.tag != qn("w:sectPr")]


def _start_new_page_at(doc: DocumentObject, element) -> None:
    """Make `element` (a body-level w:p or w:tbl) start a new page. A
    paragraph gets page_break_before, which -- unlike doc.add_page_break()
    -- doesn't leave an empty line at the top of the new page. A table
    can't carry that property, so it gets a hairline paragraph with it
    right in front."""
    if element.tag == qn("w:p"):
        Paragraph(element, doc._body).paragraph_format.page_break_before = True
        return
    marker = OxmlElement("w:p")
    element.addprevious(marker)
    paragraph_format = Paragraph(marker, doc._body).paragraph_format
    paragraph_format.page_break_before = True
    paragraph_format.space_before = Pt(0)
    paragraph_format.space_after = Pt(0)
    paragraph_format.line_spacing = Pt(1)


def _apply_pending_page_break(doc: DocumentObject, page_break_from: Optional[int]) -> Optional[int]:
    """Put a pending source-page break (see build_docx) on the first body
    element added since it was requested; stays pending if nothing was."""
    if page_break_from is None:
        return None
    added = _body_content_elements(doc)[page_break_from:]
    if not added:
        return page_break_from
    _start_new_page_at(doc, added[0])
    return None


def _apply_page_geometry(section, geometry: PageGeometry) -> None:
    configure_page(section, geometry.size_name, geometry.orientation)
    top, bottom, left, right = geometry.margins_cm
    section.top_margin, section.bottom_margin = Cm(top), Cm(bottom)
    section.left_margin, section.right_margin = Cm(left), Cm(right)


def _start_page_section(doc: DocumentObject, geometry: PageGeometry) -> None:
    """A new section (starting on a new page) with a source page's own
    paper. python-docx closes the previous section with an extra empty
    paragraph at its end; that paragraph is squeezed to a hairline so it
    can't push a full source page's content onto an extra page."""
    section = doc.add_section(WD_SECTION_START.NEW_PAGE)
    closing = doc.paragraphs[-1].paragraph_format
    closing.space_before = Pt(0)
    closing.space_after = Pt(0)
    closing.line_spacing = Pt(1)
    _apply_page_geometry(section, geometry)


def build_docx(
    blocks: List[ContentBlock],
    sampler: StyleSampler,
    page_geometries: Optional[Dict[int, PageGeometry]] = None,
) -> DocumentObject:
    """Build an in-memory python-docx Document from content blocks, sampling
    every style decision through the given StyleSampler. Pass in your own
    StyleSampler (rather than a bare config+seed) so you can call
    `sampler.summarize()` afterwards to see exactly what was sampled.

    `page_geometries` ({source page index: PageGeometry}, from
    docgen.fill.pipeline.page_geometries) gives each source page its own
    paper: the first page's geometry sets the first section, and a later
    source page whose orientation or size differs starts a new section
    with its own geometry instead of a plain page break."""
    doc = Document()
    section = doc.sections[0]
    doc_title = next((b.text for b in blocks if b.type == "heading" and b.text), "Document")
    geometries = page_geometries or {}

    _configure_section_page(section, sampler)
    first_page_index = next((b.page_index for b in blocks if b.page_index is not None), 0)
    current_geometry = geometries.get(first_page_index)
    if current_geometry is not None:
        _apply_page_geometry(section, current_geometry)
    _configure_header_footer(doc, section, doc_title, sampler)

    if sampler.should_have_toc():
        _add_toc(doc, blocks, sampler)

    seen_first_heading1 = False
    n_blocks = len(blocks)
    block_index = 0
    # Source-page boundaries (ContentBlock.page_index, set only for a
    # template filled by docgen.fill): a block on a later source page than
    # the last rendered one starts a new .docx page, so an N-page source
    # reproduces as N pages that can be compared page by page, instead of
    # every page's content flowing together onto as few pages as fit.
    # Deferred until something is actually rendered (a skipped empty block
    # or image adds nothing to put the break on).
    last_page_index: Optional[int] = None
    page_break_from: Optional[int] = None
    while block_index < n_blocks:
        block = blocks[block_index]

        if block.page_index is not None:
            if last_page_index is not None and block.page_index > last_page_index and page_break_from is None:
                geometry = geometries.get(block.page_index)
                if geometry is not None and current_geometry is not None and not geometry.same_paper(current_geometry):
                    _start_page_section(doc, geometry)
                    current_geometry = geometry
                else:
                    page_break_from = len(_body_content_elements(doc))
            last_page_index = block.page_index

        if block.column is not None:
            # Consume the whole contiguous run of column-tagged blocks that
            # share this block's page as one layout table -- see
            # ContentBlock.column/page_index's docstrings and
            # _render_column_group. Stopping at a page_index change is
            # required, not cosmetic: two pages' column=0/column=1 blocks
            # are otherwise adjacent in the flat list and would silently
            # merge into one table, interleaving two separate pages' panels.
            # Section/heading-break bookkeeping below doesn't apply inside a
            # multi-panel group (a heading here is a panel label, not a new
            # chapter of the document).
            group_end = block_index
            while (
                group_end < n_blocks
                and blocks[group_end].column is not None
                and blocks[group_end].page_index == block.page_index
            ):
                group_end += 1
            _render_column_group(doc, blocks[block_index:group_end], sampler)
            page_break_from = _apply_pending_page_break(doc, page_break_from)
            block_index = group_end
            continue

        if block.type == "heading" and block.level == 1:
            if seen_first_heading1:
                # Never on the very first level-1 heading -- that would
                # just be a pointless leading blank page/section.
                if sampler.should_start_new_section():
                    section = doc.add_section(WD_SECTION_START.NEW_PAGE)
                    # Bookkeeping, not a sampled decision: records which
                    # block index this section starts at, so
                    # docgen/stats.py can attribute estimated *pages*
                    # (not just a +1 per section) to this section's
                    # orientation -- a landscape section spanning 5 pages
                    # and one spanning 1 page shouldn't count the same.
                    sampler.note("section_start_block_index", block_index)
                    _configure_section_page(section, sampler)
                    _configure_header_footer(doc, section, block.text or doc_title, sampler)
                elif sampler.should_page_break_before_heading1():
                    doc.add_page_break()
            seen_first_heading1 = True

        handler = _DISPATCH.get(block.type)
        if handler:
            handler(doc, block, sampler, doc)
        page_break_from = _apply_pending_page_break(doc, page_break_from)
        block_index += 1

    return doc
