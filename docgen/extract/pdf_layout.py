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

import re
import unicodedata
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from .schema import TableBorderStyle, TemplateBlock, TemplatePage, TemplateTableCell

_MIN_TEXT_LAYER_CHARS = 20
_Y_TOLERANCE_PT = 2.0
_HEADING_SIZE_RATIO = 1.3

# Known ISO/US paper sizes, in PDF points (72pt/inch), portrait
# orientation -- matched against a page's own (width, height) regardless
# of which way round they come in (see _match_page_size_name).
_KNOWN_PAGE_SIZES_PT: Dict[str, Tuple[float, float]] = {
    "A3": (841.89, 1190.55),
    "A4": (595.28, 841.89),
    "A5": (419.53, 595.28),
    "Letter": (612.0, 792.0),
    "Legal": (612.0, 1008.0),
}
_PAGE_SIZE_MATCH_TOLERANCE_PT = 5.0


def _match_page_size_name(width_pt: float, height_pt: float) -> Optional[str]:
    """The known paper size (A3/A4/A5/Letter/Legal) this page's own
    dimensions match within a few points, in either orientation, or None
    if it doesn't correspond to one at all (a screenshot padded to an odd
    size, an unusual custom page)."""
    lo, hi = sorted((width_pt, height_pt))
    for name, (name_w, name_h) in _KNOWN_PAGE_SIZES_PT.items():
        name_lo, name_hi = sorted((name_w, name_h))
        if abs(lo - name_lo) <= _PAGE_SIZE_MATCH_TOLERANCE_PT and abs(hi - name_hi) <= _PAGE_SIZE_MATCH_TOLERANCE_PT:
            return name
    return None


# Largest right/bottom margin compute_page_geometry will infer, as a
# fraction of the page dimension -- ~4.5cm on A4 portrait's height, ~3.1cm
# on its width, above any real document's margin.
_MAX_TRAILING_MARGIN_FRACTION = 0.15


def compute_page_geometry(page: TemplatePage, page_blocks: List[TemplateBlock]) -> None:
    """Fill in `page`'s orientation/page_size_name/margin_*_pt fields in
    place, from its own width/height and the bounding box of everything
    docgen.extract found on it. Margins are approximated as the gap
    between the page edge and the extracted content's own bbox on that
    side -- there's no PDF page-geometry attribute to read them from
    directly. A page with no extracted blocks (e.g. a blank page) leaves
    the margin fields at their None default."""
    page.orientation = "landscape" if page.width_pt > page.height_pt else "portrait"
    page.page_size_name = _match_page_size_name(page.width_pt, page.height_pt)

    bboxes = [b.bbox for b in page_blocks if b.bbox is not None]
    if not bboxes:
        return
    # Left margin from text, not tables, when there is text: a bordered
    # table's rules sit a cell-padding's width LEFT of the margin by
    # default (so its cell text lines up with the body text), and taking
    # that edge as the margin shifted the whole generated page left by it.
    # Empty-text blocks (standalone fill-in rules) don't count either: a
    # rule is often drawn a few points left of the text it belongs with.
    text_x0s = [
        b.bbox[0] for b in page_blocks
        if b.bbox is not None and b.type not in ("table", "image") and (b.text or "").strip()
    ]
    content_x0 = min(text_x0s) if text_x0s else min(bbox[0] for bbox in bboxes)
    # From the rendered box tops, not glyph tops: the first line's glyph
    # sits a little below the top of its line box (see _box_top_pt).
    content_top = min(_box_top_pt(b) for b in page_blocks if b.bbox is not None)
    content_x1 = max(bbox[2] for bbox in bboxes)
    content_bottom = max(bbox[3] for bbox in bboxes)
    # A real PDF's content can extend right up to (or, via rounding or a
    # wide table, fractionally past) the nominal page edge -- clamp at 0
    # rather than let a page like that produce a negative margin, which
    # crashes python-docx outright (Cm(negative) -> the underlying OOXML
    # int type rejects negative EMU values) the moment it's fed to
    # section.*_margin.
    page.margin_left_pt = max(0.0, round(content_x0, 1))
    page.margin_top_pt = max(0.0, round(content_top, 1))
    # Right/bottom are capped: they measure where the content ENDS, which
    # on a short page (a one-paragraph letter, a half-filled form) or a page
    # of short lines is nowhere near the real margin -- an uncapped bottom
    # margin of ~630pt on a Letter page left a ~90pt-tall text area, pushing
    # everything past the first few lines onto extra pages. Left/top are
    # where content actually starts, so they're kept as measured.
    # The right edge of the longest line is rarely the real right margin
    # (lines stop short of it by up to a word's width), and a narrower text
    # area makes a line that fit in the source wrap in the .docx. So the
    # right margin is also capped at the left one: documents use symmetric
    # margins or a narrower right one (e.g. GOST's 30mm left / 10-15mm right).
    page.margin_right_pt = max(0.0, round(min(
        page.width_pt - content_x1, page.width_pt * _MAX_TRAILING_MARGIN_FRACTION, page.margin_left_pt,
    ), 1))
    page.margin_bottom_pt = max(0.0, round(min(page.height_pt - content_bottom, page.height_pt * _MAX_TRAILING_MARGIN_FRACTION), 1))

# Substring match against a PDF fontname (lowercased, subset tag and all
# spaces/hyphens/underscores stripped -- "DejaVu Serif", "DejaVuSerif" and
# "Dejavu-Serif" all become "dejavuserif") -> the family to write into the
# .docx. Order matters: checked top to bottom, first hit wins, so more
# specific names come first ("arialnarrow" before "arial", "dejavusansmono"
# before "dejavusans", "ptastraserif" before "ptserif").
#
# Metric-compatible clones map to the family they clone, since that's what
# the .docx should say and every renderer substitutes it back correctly:
# Liberation/Tinos/Arimo/Cousine, the URW Nimbus fonts Ghostscript embeds,
# GNU FreeFont, Carlito/Caladea, and PT Astra Serif (the Russian
# government's Times New Roman replacement). Families with no metric
# twin among the Word core fonts (DejaVu, PT Sans/Serif) keep their own
# name: mapping DejaVu Serif to Times New Roman -- the old fallback for any
# unrecognized font -- made every line of such a document visibly narrower
# than the source. Those families are installed in docker/Dockerfile; a
# Word machine without them substitutes a similar font.
_FONT_NAME_HINTS: List[Tuple[str, str]] = [
    ("ptastraserif", "Times New Roman"),
    ("ptastrasans", "Arial"),
    ("times", "Times New Roman"),
    ("tinos", "Times New Roman"),
    ("liberationserif", "Times New Roman"),
    ("nimbusroman", "Times New Roman"),
    ("freeserif", "Times New Roman"),
    ("georgia", "Georgia"),
    ("cambria", "Cambria"),
    ("caladea", "Cambria"),
    ("calibri", "Calibri"),
    ("carlito", "Calibri"),
    ("verdana", "Verdana"),
    ("tahoma", "Tahoma"),
    ("consolas", "Courier New"),
    ("courier", "Courier New"),
    ("cousine", "Courier New"),
    ("liberationmono", "Courier New"),
    ("nimbusmono", "Courier New"),
    ("freemono", "Courier New"),
    ("dejavusansmono", "DejaVu Sans Mono"),
    ("dejavuserif", "DejaVu Serif"),
    ("dejavusans", "DejaVu Sans"),
    ("ptserif", "PT Serif"),
    ("ptsans", "PT Sans"),
    ("ptmono", "PT Mono"),
    ("arialnarrow", "Arial Narrow"),
    ("liberationsansnarrow", "Arial Narrow"),
    ("arial", "Arial"),
    ("helvetica", "Arial"),
    ("arimo", "Arial"),
    ("liberationsans", "Arial"),
    ("nimbussans", "Arial"),
    ("freesans", "Arial"),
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
    for separator in (" ", "-", "_"):
        name = name.replace(separator, "")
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


# How close a line's own right edge must be to the page's right text
# margin, and how far its left edge must sit past the page's left text
# margin, before it's confidently called "right-aligned" rather than a
# normal left-margin-anchored line that just happens to wrap short (e.g.
# an indented field label like "от" or "телефон:") -- both in PDF points.
_RIGHT_ALIGN_EDGE_TOLERANCE_PT = 15.0
_RIGHT_ALIGN_MIN_LEFT_INDENT_PT = 80.0
# Tighter than the right-align edge tolerance above: a short, merely-
# indented label (e.g. "от" at 14.75pt off page-center in the real form
# this was tuned against) can coincidentally land within a loose center
# tolerance without actually being a centered line -- 10pt still catches
# genuinely centered headings/captions (typically within a couple points)
# while excluding that case.
_CENTER_TOLERANCE_PT = 10.0
_CENTER_MAX_WIDTH_FRACTION = 0.6

# Minimum width for a vector rect to count as a fill-in-the-blank underline
# rather than some other thin decorative line (a table rule, a divider) --
# and the max height for a rect to be "thin" (a rule, not a filled box).
_BLANK_BAR_MIN_WIDTH_PT = 8.0
_BLANK_BAR_MAX_HEIGHT_PT = 2.0
# A blank bar attaches to the text line directly above it only when it
# starts within this many points of that line's bottom -- i.e. it's really
# on the same visual row ("Label: ______"), not a separate blank row.
_BLANK_BAR_ATTACH_TOLERANCE_PT = 3.0
# ...and may also start this far ABOVE the line's glyph bottom: an
# underline drawn through the descender area ("Подпись заявителя ____",
# rule 0.6pt above the label's bbox bottom) is still that label's blank.
_BLANK_BAR_ATTACH_OVERLAP_PT = 2.0
# ...and only when the bar's own left edge is at or after (allowing a
# small rounding allowance) the line's own LEFT edge -- not its right edge,
# since a compound line's inline blanks (e.g. "«___» ________ 20__ г." --
# day/month/year, each its own short rule positioned WITHIN the line's own
# text span, not after it) legitimately start well before the line's text
# ends. This still rejects a bar that starts before the line even begins:
# a grid of repeating blank rows (several rows sharing one left edge, e.g.
# under "от" in the form this was tuned against) can put one of those
# rows' bars within the vertical tolerance above a *different*, unrelated,
# more-indented line -- attaching it there without this check inflated
# that line's rendered width by the whole bar, in one real case over
# 200pt of pure overlap, wrapping a line that fit on one row in the source
# PDF onto two in the rendered .docx.
_BLANK_BAR_X_OVERLAP_TOLERANCE_PT = 5.0


def _text_margins(lines: List[List[Dict[str, Any]]]) -> Tuple[float, float]:
    """(left_margin, right_edge) for the page's body text -- the minimum
    x0 and maximum x1 across every line. Deliberately simple (not a modal/
    majority vote): a single full-width paragraph line is enough to pin
    down both true margins, and this page's shortest, most-indented lines
    are exactly the ones _detect_alignment needs to compare against them."""
    if not lines:
        return 0.0, 0.0
    left_margin = min(min(w["x0"] for w in line) for line in lines)
    right_edge = max(max(w["x1"] for w in line) for line in lines)
    return left_margin, right_edge


def _detect_alignment(x0: float, x1: float, left_margin: float, right_edge: float) -> Optional[str]:
    """None means "don't override" -- leave the existing StyleSampler-driven
    left/justify roll in place, which is right for the common case (a
    normal paragraph anchored to the left margin). Only overrides for the
    two patterns a real form/letter needs and a page-margin heuristic can
    actually tell apart confidently: a block indented well past the left
    margin whose right edge still hits the page's right margin (a
    right-aligned address block), or a short line centered on the body's
    own width (a centered heading or centered caption)."""
    if x1 >= right_edge - _RIGHT_ALIGN_EDGE_TOLERANCE_PT and x0 - left_margin >= _RIGHT_ALIGN_MIN_LEFT_INDENT_PT:
        return "right"
    body_width = right_edge - left_margin
    if body_width <= 0:
        return None
    center = (x0 + x1) / 2
    page_center = (left_margin + right_edge) / 2
    if abs(center - page_center) <= _CENTER_TOLERANCE_PT and (x1 - x0) <= _CENTER_MAX_WIDTH_FRACTION * body_width:
        return "center"
    return None


# A line whose left edge sits at least this far from the page's own left
# text margin (either way), and isn't flagged "right" or "center" by
# _detect_alignment, gets that offset reproduced as a real left indent --
# a form's field labels indented well into the page ("от" ~226pt in), but
# also the few points between body text and a borderless table's cells
# (their cell padding), or a rule drawn slightly left of the text. This
# used to be 20pt, which snapped every smaller offset to the margin -- the
# layout metric measured those as a whole page of blocks off by 2-5pt.
# Anything under 1pt is glyph-bbox noise, not layout.
_LEFT_INDENT_MIN_PT = 1.0


def _detect_left_indent(x0: float, left_margin: float, alignment: Optional[str]) -> Optional[float]:
    if alignment is not None:
        return None  # left_indent and CENTER/RIGHT jc would just fight each other
    indent = x0 - left_margin
    return round(indent, 1) if abs(indent) >= _LEFT_INDENT_MIN_PT else None


# Vertical layout model (_assign_space_before): every text block is laid
# out with an EXACT line height, line_pitch_pt -- this factor times its
# font size for a single line, the measured top-to-top pitch for a wrapped
# paragraph (_merge_wrapped_lines), or less when the next line sits closer
# in the source -- and space_before_pt is the exact remainder up to the
# next block's top. Nothing depends on the rendering font's own ascent/
# descent/leading any more: with "single" spacing, a DejaVu/Times line
# rendered ~1.16x its size, a few tenths short of any fixed estimate, and
# small gaps were snapped to 0 on top -- measured with
# docgen/samples/layout_metric.py, every tight line (a wrapped table cell,
# an address block) drifted 1-2pt, adding up over a page.
_RENDERED_LINE_HEIGHT_FACTOR = 1.2
_MIN_LINE_HEIGHT_FACTOR = 1.0  # an exact line height never goes below this (glyphs would clip)
_DEFAULT_LINE_FONT_SIZE_PT = 11.0
# A standalone fill-in rule renders as a 1pt-tall paragraph with a 0.5pt
# bottom border (docgen/builder.py), not as a full text line. Measured on
# LibreOffice: the paragraph takes 1.5pt in all, and the rule is drawn
# 1.21pt below its top.
_RULE_RENDERED_HEIGHT_PT = 1.5
_RULE_LINE_OFFSET_PT = 1.21
# docgen/builder.py follows an extracted table with a 1pt spacer paragraph.
_TABLE_SPACER_PT = 1.0
# Table border styles whose top and bottom rules the builder draws.
_RULED_TABLE_BORDER_STYLES = ("full", "horizontal_only")


def _is_text_block(block: TemplateBlock) -> bool:
    return block.type in ("paragraph", "heading", "list") and bool((block.text or "").strip())


def _is_rule_block(block: TemplateBlock) -> bool:
    return (
        block.type == "paragraph" and not (block.text or "").strip() and block.trailing_blank_width_pt is not None
    )


def _font_size(block: TemplateBlock) -> float:
    return block.font_size_pt or _DEFAULT_LINE_FONT_SIZE_PT


def _line_count(block: TemplateBlock) -> int:
    """Lines in a (possibly wrapped) text block: from its height and pitch."""
    if block.line_pitch_pt is None or block.line_pitch_pt <= 0:
        return 1
    return max(1, 1 + round((block.bbox[3] - block.bbox[1] - _font_size(block)) / block.line_pitch_pt))


# Where a glyph's top lands inside an exact-height line box, measured on
# LibreOffice for DejaVu Serif / Times New Roman / Arial at 9-14pt with
# line heights of 1.0-2.0x the size: a small font-dependent constant, plus
# 80% of whatever the line height exceeds the font size by (the other 20%
# goes below the baseline).
_GLYPH_TOP_BASE_FACTOR = 0.03
_GLYPH_TOP_EXTRA_SHARE = 0.8


def _table_rule_half_pt(block: TemplateBlock) -> float:
    """Half the thickness of a ruled table's top/bottom rule. pdfplumber puts
    a table's bbox on its rules' centers, but LibreOffice draws the rules
    inside the table's box, so the box starts half a rule above bbox top
    and ends half a rule below bbox bottom."""
    if block.table_border_style not in _RULED_TABLE_BORDER_STYLES:
        return 0.0
    return (block.table_border_width_pt or 0.0) / 2


def _box_top_pt(block: TemplateBlock) -> float:
    """Top of the box the builder renders this block in -- for text, its
    first line box, which starts above the glyph top pdfplumber measures by
    the glyph's offset within an exact line of line_pitch_pt; for a rule,
    its 1pt paragraph, whose bottom border is the rule itself; for a ruled
    table, half its top rule above the rule's center."""
    if _is_rule_block(block):
        return block.bbox[1] - _RULE_LINE_OFFSET_PT
    if block.type == "table":
        return block.bbox[1] - _table_rule_half_pt(block)
    if _is_text_block(block) and block.line_pitch_pt is not None:
        size = _font_size(block)
        offset = _GLYPH_TOP_BASE_FACTOR * size + _GLYPH_TOP_EXTRA_SHARE * (block.line_pitch_pt - size)
        return block.bbox[1] - offset
    return block.bbox[1]


def _rendered_bottom_pt(block: TemplateBlock) -> float:
    """Where the builder's rendering of this block ends: a text block's
    exact line boxes, a rule's 1pt paragraph, or anything else's own bbox
    (a table's row heights / an image's size are reproduced exactly)."""
    if _is_rule_block(block):
        return _box_top_pt(block) + _RULE_RENDERED_HEIGHT_PT
    if _is_text_block(block):
        pitch = block.line_pitch_pt or _font_size(block) * _RENDERED_LINE_HEIGHT_FACTOR
        return _box_top_pt(block) + _line_count(block) * pitch
    if block.type == "table":
        # plus the 1pt spacer paragraph the builder puts after every table
        return block.bbox[3] + _table_rule_half_pt(block) + _TABLE_SPACER_PT
    return block.bbox[3]


def _assign_space_before(blocks: List[TemplateBlock]) -> None:
    """Sets, in place and in document order (blocks sorted by top), each
    text block's exact line height (line_pitch_pt, see the model above) and
    every block's space_before_pt: the gap from the previous block's
    rendered bottom to this block's top.

    A single-line text block followed closely by the next block (a tight
    group: pitch below the default line height) gets its line height
    shrunk to exactly that pitch, so the next line needs no space at all.

    Blocks in a side-by-side column (`column` set, see
    _assign_side_by_side_columns) are measured against the previous block
    of the SAME column -- each column renders as its own cell, stacked
    independently -- and the first block after a column region against
    the lowest point of either column."""
    for block in blocks:
        if block.bbox is not None and _is_text_block(block) and block.line_pitch_pt is None:
            block.line_pitch_pt = round(_font_size(block) * _RENDERED_LINE_HEIGHT_FACTOR, 2)

    flow_prev: Optional[TemplateBlock] = None
    flow_bottom: Optional[float] = None
    column_prev: Dict[int, TemplateBlock] = {}
    region_start_prev: Optional[TemplateBlock] = None
    region_top = 0.0

    def bottom_after(prev: TemplateBlock, next_block: TemplateBlock) -> float:
        # Tighten a single-line text block's exact line height to the
        # source's pitch when the next line (same size) starts inside the
        # default one -- glyph-to-glyph pitch equals box-to-box pitch then.
        if (
            _is_text_block(prev) and _line_count(prev) == 1
            and _is_text_block(next_block) and _font_size(next_block) == _font_size(prev)
        ):
            pitch = next_block.bbox[1] - prev.bbox[1]
            minimum = _font_size(prev) * _MIN_LINE_HEIGHT_FACTOR
            if minimum <= pitch < prev.line_pitch_pt:
                prev.line_pitch_pt = round(pitch, 2)
                next_block.line_pitch_pt = min(next_block.line_pitch_pt or pitch, round(pitch, 2))
        return _rendered_bottom_pt(prev)

    for block in blocks:
        if block.bbox is None:
            continue
        top = block.bbox[1]
        if block.column is None:
            if column_prev:
                bottoms = [_rendered_bottom_pt(b) for b in column_prev.values()]
                if flow_bottom is not None:
                    bottoms.append(flow_bottom)
                flow_bottom, flow_prev, column_prev = max(bottoms), None, {}
            prev_bottom = bottom_after(flow_prev, block) if flow_prev is not None else flow_bottom
        else:
            if not column_prev:
                region_start_prev = flow_prev
                region_top = _box_top_pt(block)
            prev = column_prev.get(block.column, region_start_prev)
            prev_bottom = bottom_after(prev, block) if prev is not None else None
        if prev_bottom is not None:
            block.space_before_pt = round(max(0.0, _box_top_pt(block) - prev_bottom), 1)
        elif block.column is None:
            # The page's first block sits right at the top margin (which
            # compute_page_geometry measured from this very block).
            block.space_before_pt = 0.0
        else:
            # A column's first block in a region that opens the page: both
            # cells start at the region's top, so this column's own offset
            # below that top is its whole spacing.
            block.space_before_pt = round(max(0.0, _box_top_pt(block) - region_top), 1)
        if block.column is None:
            flow_prev, flow_bottom = block, None
        else:
            column_prev[block.column] = block


# Two-column layout detection (_detect_column_split / _split_line_at_column
# / _assign_side_by_side_columns). A right column is a set of at least
# _MIN_COLUMN_PAIR_ROWS lines that start at one shared x (within
# _COLUMN_X_TOLERANCE_PT) well right of the margin, each with a left-column
# line beside it at about the same height -- that last condition is what
# separates real columns from an ordinary indented block. The two columns'
# lines don't have to share rows: real columns flow independently (their
# baselines are routinely offset by a fraction of a line).
_MIN_COLUMN_PAIR_ROWS = 3
_COLUMN_X_TOLERANCE_PT = 4.0
_MIN_COLUMN_OFFSET_PT = 80.0
# A word gap this wide that contains the column split separates the two
# columns even though it's far below _COLUMN_GAP_MIN_PT (a left-column
# line that runs almost up to the right column).
_MIN_SPLIT_WORD_GAP_PT = 8.0

_BBox = Tuple[float, float, float, float]


# Two independently flowing columns' baselines can be offset by up to
# about half a line pitch -- more than one line height when lines are
# spaced out (a 24pt pitch put them 11.9pt apart against an 11pt height).
_BESIDE_LINE_HEIGHTS = 1.5


def _has_neighbor_beside(bbox: _BBox, others: List[_BBox]) -> bool:
    """Some bbox in `others` sits at about the same height as `bbox` --
    their vertical centers within _BESIDE_LINE_HEIGHTS line heights."""
    height = bbox[3] - bbox[1]
    center = (bbox[1] + bbox[3]) / 2
    return any(
        abs((o[1] + o[3]) / 2 - center) <= _BESIDE_LINE_HEIGHTS * max(height, o[3] - o[1]) for o in others
    )


def _wide_gap_word_starts(lines: List[List[Dict[str, Any]]], left_margin: float) -> List[float]:
    """x0 of every word that follows a gap wider than normal word spacing
    (_MIN_SPLIT_WORD_GAP_PT) well right of the margin -- where a second
    column starts INSIDE a line that _split_line_by_column_gap left whole
    because the gap was under _COLUMN_GAP_MIN_PT (a two-column requisites
    table whose left cells run to within a few dozen points of the right)."""
    starts: List[float] = []
    for line in lines:
        ordered = sorted(line, key=lambda w: w["x0"])
        for prev_word, word in zip(ordered, ordered[1:]):
            if (
                word["x0"] - prev_word["x1"] >= _MIN_SPLIT_WORD_GAP_PT
                and word["x0"] - left_margin >= _MIN_COLUMN_OFFSET_PT
            ):
                starts.append(word["x0"])
    return starts


def _detect_column_split(
    bboxes: List[_BBox], left_margin: float, inline_starts: Optional[List[float]] = None
) -> Optional[float]:
    """The x where a side-by-side right column starts, or None. Also
    considers `inline_starts` (_wide_gap_word_starts): a column start
    shared by at least _MIN_COLUMN_PAIR_ROWS lines' inner words counts
    too -- those have left text beside them by construction."""
    if inline_starts:
        ordered = sorted(inline_starts)
        for i, start in enumerate(ordered):
            if sum(1 for x in ordered[i:] if x - start <= _COLUMN_X_TOLERANCE_PT) >= _MIN_COLUMN_PAIR_ROWS:
                return start
    starts = sorted(b[0] for b in bboxes if b[0] - left_margin >= _MIN_COLUMN_OFFSET_PT)
    best: Optional[float] = None
    best_pairs = 0
    for i, start in enumerate(starts):
        cluster_top = start + _COLUMN_X_TOLERANCE_PT
        if i > 0 and starts[i - 1] >= start - _COLUMN_X_TOLERANCE_PT:
            continue  # this cluster was already counted from an earlier start
        right = [b for b in bboxes if start - 0.01 <= b[0] <= cluster_top]
        left = [b for b in bboxes if b[2] <= start - 1.0]
        pairs = sum(1 for b in right if _has_neighbor_beside(b, left))
        if pairs > best_pairs:
            best, best_pairs = start, pairs
    return best if best_pairs >= _MIN_COLUMN_PAIR_ROWS else None


def _split_line_at_column(line: List[Dict[str, Any]], split: float) -> List[List[Dict[str, Any]]]:
    """Cut a line whose words straddle the column split at the word gap
    that contains it, when that gap is wider than normal word spacing."""
    ordered = sorted(line, key=lambda w: w["x0"])
    for i in range(1, len(ordered)):
        prev_word, word = ordered[i - 1], ordered[i]
        if (
            prev_word["x1"] < split <= word["x0"] + _COLUMN_X_TOLERANCE_PT
            and word["x0"] - prev_word["x1"] >= _MIN_SPLIT_WORD_GAP_PT
        ):
            return [ordered[:i], ordered[i:]]
    return [line]


def _assign_side_by_side_columns(blocks: List[TemplateBlock], left_margin: float, split: Optional[float]) -> None:
    """Tags the blocks of each two-column region with `column` 0/1 plus
    `column_x0_pt`, so docgen/builder.py renders the two sides next to
    each other (a borderless layout table) instead of stacking every
    right-column line under the left column's -- a document header with
    the addressee on the left and payment details on the right, or a
    key/value form with values at a fixed x.

    A region is a maximal run of text blocks (top-to-bottom) that each sit
    entirely on one side of `split`, with at least _MIN_COLUMN_PAIR_ROWS
    right-column blocks that have a left-column block beside them. A
    table/image, or a line crossing the split (a full-width paragraph),
    ends the region. Indents are re-based on the block's own column, and
    "center" alignment (measured against the whole page) is dropped
    inside a column, where it no longer means anything."""
    if split is None:
        return

    def side(block: TemplateBlock) -> Optional[int]:
        if block.type not in ("paragraph", "heading") or block.bbox is None or block.right_tab_stop_pt is not None:
            return None
        if block.bbox[0] >= split - _COLUMN_X_TOLERANCE_PT:
            return 1
        if block.bbox[2] <= split:
            return 0
        return None

    def flush(region: List[TemplateBlock]) -> None:
        left = [b.bbox for b in region if side(b) == 0]
        right = [b for b in region if side(b) == 1 and _has_neighbor_beside(b.bbox, left)]
        if len(right) < _MIN_COLUMN_PAIR_ROWS:
            return
        # Rows whose two sides share a baseline are a table-like grid, not
        # two independently flowing columns: those stay in the normal flow,
        # where _merge_row_fragments keeps each row on one line with tab
        # stops -- in two separate cells, a fake value that wraps on one
        # side would push that side's later rows out of line.
        aligned = sum(1 for b in right if any(abs(b.bbox[1] - l[1]) <= _Y_TOLERANCE_PT for l in left))
        if aligned * 2 > len(right):
            return
        for block in region:
            column = side(block)
            column_x0 = left_margin if column == 0 else split
            block.column = column
            block.column_x0_pt = round(column_x0, 1)
            # "center" was judged against the whole page, and "right" on a
            # line that starts right at its column's edge is just a
            # column-left line that happens to reach the page's right edge.
            if block.alignment == "center" or (
                block.alignment == "right" and abs(block.bbox[0] - column_x0) <= _COLUMN_X_TOLERANCE_PT
            ):
                block.alignment = None
            block.left_indent_pt = _detect_left_indent(block.bbox[0], column_x0, block.alignment)

    region: List[TemplateBlock] = []
    for block in blocks:
        if side(block) is not None:
            region.append(block)
        else:
            flush(region)
            region = []
    flush(region)


def _merge_row_fragments(blocks: List[TemplateBlock], column_split: Optional[float] = None) -> List[TemplateBlock]:
    """Joins the text fragments of one visual row (same band, same column)
    into a single line: "\t" between fragments and a left tab stop at each
    later fragment's own x. _split_line_by_column_gap cuts a row at every
    wide gap (so two unrelated columns don't garble together), which left
    a borderless table's cells, or a form row's label and value, as
    separate blocks -- rendered one under another, doubling each row's
    height. On one line with tab stops they keep both their row and their x.

    Only plain left-aligned text fragments are joined; a fill-in-only
    block, a centered/right-aligned piece, or anything before a right-flush
    pair (right_tab_stop_pt) ends the run. A fragment that starts right at
    the page's detected column split is the right half of a line
    _split_line_at_column cut, so it's joined back whatever alignment the
    page-edge test gave it (it often ends at the page's right text edge,
    which _detect_alignment reads as "right")."""
    def at_split(block: TemplateBlock) -> bool:
        return column_split is not None and abs(block.bbox[0] - column_split) <= _COLUMN_X_TOLERANCE_PT

    def joinable(block: TemplateBlock) -> bool:
        return (
            block.type in ("paragraph", "heading") and block.bbox is not None and bool((block.text or "").strip())
            and (block.alignment is None or at_split(block))
        )

    merged: List[TemplateBlock] = []
    for block in blocks:
        prev = merged[-1] if merged else None
        if (
            prev is not None and joinable(prev) and joinable(block)
            and prev.column == block.column
            and abs(block.bbox[1] - prev.bbox[1]) <= _Y_TOLERANCE_PT
            and block.bbox[0] > prev.bbox[2]
            and prev.right_tab_stop_pt is None and prev.trailing_blank_width_pt is None
        ):
            merged[-1] = TemplateBlock(
                type=prev.type, page_index=prev.page_index,
                text=f"{prev.text}\t{block.text}", level=prev.level,
                bbox=(prev.bbox[0], min(prev.bbox[1], block.bbox[1]), block.bbox[2], max(prev.bbox[3], block.bbox[3])),
                font_name=prev.font_name, font_size_pt=prev.font_size_pt, bold=prev.bold, italic=prev.italic,
                color_rgb=prev.color_rgb, left_indent_pt=prev.left_indent_pt,
                trailing_blank_width_pt=block.trailing_blank_width_pt,
                right_tab_stop_pt=block.right_tab_stop_pt,
                column=prev.column, column_x0_pt=prev.column_x0_pt,
                tab_stops_pt=(prev.tab_stops_pt or []) + [round(block.bbox[0], 1)] + (block.tab_stops_pt or []),
            )
        else:
            merged.append(block)
    return merged


# Consecutive lines no further apart than this many font sizes (top to
# top) can be one wrapped paragraph; a larger gap is a paragraph break.
_WRAP_MAX_PITCH_FONT_SIZES = 1.6
# Continuation lines must start within this of the first line's x.
_WRAP_X_TOLERANCE_PT = 2.0


def _next_word_fits(line: TemplateBlock, next_line: TemplateBlock, right_edge: float) -> bool:
    """Whether next_line's first word would still have fit at the end of
    `line` -- if it would, `line` ended by choice (a paragraph end, a
    heading), not because it ran out of room. Word width estimated from
    `line`'s own average character width."""
    text = (line.text or "").strip()
    first_word = (next_line.text or "").split()[0] if (next_line.text or "").split() else ""
    char_width = (line.bbox[2] - line.bbox[0]) / max(1, len(text))
    return line.bbox[2] + char_width * (1 + len(first_word)) <= right_edge


def _merge_wrapped_lines(blocks: List[TemplateBlock], right_edge: float) -> List[TemplateBlock]:
    """Re-joins a paragraph that the PDF wrapped over several lines -- each
    line was its own block, so a longer fake value in line 1 wrapped IN THE
    .DOCX onto an extra line of its own and pushed everything below down a
    line. As one paragraph, the text re-wraps naturally and the paragraph
    keeps its line count unless the whole text grew by a full line.

    A line continues the previous one when the next line's first word
    wouldn't have fit at the end of the previous one (it wrapped), and the
    two share left edge, column, font and style at a normal line pitch.
    The measured pitch becomes the paragraph's exact line height. Lines
    carrying tabs, fill-in blanks or right-flush pairs are layout, never
    merged."""
    def plain(block: TemplateBlock) -> bool:
        return (
            block.type in ("paragraph", "heading") and block.bbox is not None and bool((block.text or "").strip())
            and "\t" not in (block.text or "") and block.trailing_blank_width_pt is None
            and block.right_tab_stop_pt is None and block.alignment is None
        )

    merged: List[TemplateBlock] = []
    last_line: Optional[TemplateBlock] = None  # the previous block's LAST line, for the wrap test
    for block in blocks:
        prev = merged[-1] if merged else None
        if (
            prev is not None and last_line is not None and plain(prev) and plain(block)
            and prev.type == block.type and prev.column == block.column
            and (prev.font_name, prev.font_size_pt, prev.bold, prev.italic)
            == (block.font_name, block.font_size_pt, block.bold, block.italic)
            and abs(block.bbox[0] - last_line.bbox[0]) <= _WRAP_X_TOLERANCE_PT
            and 0 < block.bbox[1] - last_line.bbox[1] <= _WRAP_MAX_PITCH_FONT_SIZES * _font_size(last_line)
            and not _next_word_fits(last_line, block, right_edge)
        ):
            merged[-1] = TemplateBlock(
                type=prev.type, page_index=prev.page_index, text=f"{prev.text} {block.text}", level=prev.level,
                bbox=(min(prev.bbox[0], block.bbox[0]), prev.bbox[1], max(prev.bbox[2], block.bbox[2]), block.bbox[3]),
                font_name=prev.font_name, font_size_pt=prev.font_size_pt, bold=prev.bold, italic=prev.italic,
                color_rgb=prev.color_rgb, left_indent_pt=prev.left_indent_pt,
                column=prev.column, column_x0_pt=prev.column_x0_pt,
                line_pitch_pt=prev.line_pitch_pt or round(block.bbox[1] - last_line.bbox[1], 2),
            )
        else:
            merged.append(block)
        last_line = block
    return merged


_DUPLICATE_BAR_TOLERANCE_PT = 1.0


def _collect_blank_bars(page: Any) -> List[Dict[str, float]]:
    """Fill-in-the-blank underlines in a real form are drawn as thin filled
    vector rectangles (pdfplumber `page.rects`) OR as true zero-height
    vector line segments (`page.lines`) -- pdfplumber's word/line
    extraction never sees either as text. Which one a given PDF uses is
    just a rendering choice of whatever produced it (confirmed on two
    different real forms, one all-rects, the other all-lines with not a
    single matching rect) -- a form drawn entirely with `page.lines` had
    EVERY one of its blanks silently dropped when only `page.rects` was
    scanned, not merged/simplified like the deliberate compound-line
    handling elsewhere in this file. Filtered to "thin/flat and wide
    enough to plausibly be a blank line", not any of a page's other
    rects/lines (table cell borders, decorative boxes, vertical rules)."""
    bars = []
    for r in page.rects:
        width = r["x1"] - r["x0"]
        height = r["bottom"] - r["top"]
        if height <= _BLANK_BAR_MAX_HEIGHT_PT and width >= _BLANK_BAR_MIN_WIDTH_PT:
            bars.append({"x0": r["x0"], "x1": r["x1"], "top": r["top"], "bottom": r["bottom"]})
    for l in page.lines:
        width = l["x1"] - l["x0"]
        height = l["bottom"] - l["top"]
        if height <= _BLANK_BAR_MAX_HEIGHT_PT and width >= _BLANK_BAR_MIN_WIDTH_PT:
            bars.append({"x0": l["x0"], "x1": l["x1"], "top": l["top"], "bottom": l["bottom"]})
    # One visual rule is sometimes drawn twice -- a thin rect AND a line
    # segment on top of it (LibreOffice does this for a paragraph border) --
    # which produced two standalone blank lines for one rule. Keep one.
    unique: List[Dict[str, float]] = []
    for bar in bars:
        if not any(
            abs(bar["x0"] - u["x0"]) <= _DUPLICATE_BAR_TOLERANCE_PT and abs(bar["x1"] - u["x1"]) <= _DUPLICATE_BAR_TOLERANCE_PT
            and abs(bar["top"] - u["top"]) <= _DUPLICATE_BAR_TOLERANCE_PT
            for u in unique
        ):
            unique.append(bar)
    return unique


# A form checkbox: a small, (nearly) square vector rect -- bigger than a
# blank-bar's thickness, smaller than any real box/cell. Checked when a mark
# sits inside it: an "X"/tick glyph, a filled inner square, or a line.
_CHECKBOX_MIN_SIDE_PT = 5.0
_CHECKBOX_MAX_SIDE_PT = 16.0
_CHECKBOX_MAX_SIDE_DIFF_PT = 1.5
_CHECKBOX_MARK_CHARS = {"x", "X", "\u00d7", "v", "V", "\u2713", "\u2714", "\u2715", "\u2716", "\u2717", "\u2718"}


def _inside(inner: Dict[str, float], outer: Dict[str, float], tolerance: float = 1.0) -> bool:
    return (
        inner["x0"] >= outer["x0"] - tolerance and inner["x1"] <= outer["x1"] + tolerance
        and inner["top"] >= outer["top"] - tolerance and inner["bottom"] <= outer["bottom"] + tolerance
    )


def _same_bbox(a: Dict[str, float], b: Dict[str, float], tolerance: float = 1.0) -> bool:
    return all(abs(a[key] - b[key]) <= tolerance for key in ("x0", "x1", "top", "bottom"))


def _collect_checkbox_words(
    page: Any, words: List[Dict[str, Any]], exclude_bboxes: List[tuple], font_size: float
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Checkboxes are drawn, not typed -- pdfplumber's word extraction never
    sees them, and the schema had no way to represent one, so a form's
    "☐ Male ☐ Female" came out as "Male Female". Each checkbox rect becomes
    a pseudo-word "☐" (or "☒" when a mark is found inside it) at the box's
    own position, so it flows through line grouping, column splitting and
    styling exactly like a real word; classify.py then turns it into a
    "checkbox" FieldSlot whose state docgen.fill re-rolls.

    Returns (checkbox pseudo-words, `words` minus any mark glyph consumed
    as a checkbox's "checked" state). Rects inside `exclude_bboxes`
    (tables) are skipped -- a tiny table cell is not a checkbox."""
    candidates = []
    for rect in page.rects:
        width = rect["x1"] - rect["x0"]
        height = rect["bottom"] - rect["top"]
        if not (_CHECKBOX_MIN_SIDE_PT <= width <= _CHECKBOX_MAX_SIDE_PT and _CHECKBOX_MIN_SIDE_PT <= height <= _CHECKBOX_MAX_SIDE_PT):
            continue
        if abs(width - height) > _CHECKBOX_MAX_SIDE_DIFF_PT:
            continue
        center_x, center_y = (rect["x0"] + rect["x1"]) / 2, (rect["top"] + rect["bottom"]) / 2
        if any(_point_in_bbox(center_x, center_y, bbox) for bbox in exclude_bboxes):
            continue
        candidates.append({"x0": rect["x0"], "x1": rect["x1"], "top": rect["top"], "bottom": rect["bottom"], "checked": False})

    # Largest first, so a square nested inside another one (a filled check
    # mark drawn as its own inner rect) is seen after its outer box and
    # marks it checked instead of becoming a second checkbox.
    candidates.sort(key=lambda b: (b["x1"] - b["x0"]) * (b["bottom"] - b["top"]), reverse=True)
    boxes: List[Dict[str, Any]] = []
    for candidate in candidates:
        outer = next((box for box in boxes if _inside(candidate, box)), None)
        if outer is not None:
            outer["checked"] = True
        else:
            boxes.append(candidate)

    consumed: set = set()
    for box in boxes:
        box_area = (box["x1"] - box["x0"]) * (box["bottom"] - box["top"])
        for rect in page.rects:
            rect_area = (rect["x1"] - rect["x0"]) * (rect["bottom"] - rect["top"])
            if rect.get("fill") and rect_area < box_area * 0.8 and _inside(rect, box):
                box["checked"] = True
        for line in page.lines:
            if _inside(line, box):
                box["checked"] = True  # an "X" or tick drawn as line segments
        for curve in getattr(page, "curves", []):
            # A curve tracing the box's own outline (some producers draw the
            # square as a path, not a rect) is the box itself, not a mark.
            if _inside(curve, box) and not _same_bbox(curve, box):
                box["checked"] = True
        for index, word in enumerate(words):
            if word["text"] in _CHECKBOX_MARK_CHARS and _inside(word, box, tolerance=2.0):
                box["checked"] = True
                consumed.add(index)

    checkbox_words = [
        {
            "text": "\u2612" if box["checked"] else "\u2610",
            "x0": box["x0"], "x1": box["x1"], "top": box["top"], "bottom": box["bottom"],
            # The surrounding text's size, not the box's own height: a
            # pseudo-word with a larger "size" would make its whole line
            # look like a heading to _is_heading_line.
            "size": font_size, "fontname": "", "non_stroking_color": None,
        }
        for box in boxes
    ]
    remaining = [word for index, word in enumerate(words) if index not in consumed]
    return checkbox_words, remaining


def has_text_layer(page: Any) -> bool:
    """True if extract_text() yields a non-trivial amount of real text --
    scanned/photographed pages have no text layer at all, only an image."""
    text = page.extract_text() or ""
    return len(text.strip()) >= _MIN_TEXT_LAYER_CHARS


# pdfminer's placeholder for a glyph it couldn't map to Unicode (no or
# broken ToUnicode CMap).
_CID_PLACEHOLDER_RE = re.compile(r"\(cid:\d+\)")
# Fraction of a page's non-space characters that must look broken before
# its text layer is distrusted -- well above the stray symbol or accented
# letter real text has.
_GARBLED_TEXT_RATIO = 0.3
# Accented Latin-1 letters (À-ÿ): what Cyrillic text decoded with the wrong
# single-byte code page turns into ("Привет" -> "Ïðèâåò").
_LATIN1_ACCENTED_RANGE = ("\u00c0", "\u00ff")


def garbled_text_ratio(text: str) -> float:
    """Share of `text`'s non-space characters that look like a broken font
    encoding rather than real text: pdfminer "(cid:N)" placeholders,
    private-use/unassigned/control characters and U+FFFD, and -- when
    they dominate the page's letters -- accented Latin-1 letters, the
    signature of Cyrillic mis-decoded through a Western code page."""
    cid_chars = sum(len(m.group(0)) for m in _CID_PLACEHOLDER_RE.finditer(text))
    rest = _CID_PLACEHOLDER_RE.sub("", text)
    chars = [c for c in rest if not c.isspace()]
    total = len(chars) + cid_chars
    if total == 0:
        return 0.0
    broken = sum(1 for c in chars if c == "\ufffd" or unicodedata.category(c) in ("Co", "Cn", "Cc", "Cs"))
    letters = [c for c in chars if c.isalpha()]
    lo, hi = _LATIN1_ACCENTED_RANGE
    accented = sum(1 for c in letters if lo <= c <= hi)
    if letters and accented / len(letters) > _GARBLED_TEXT_RATIO:
        broken += accented
    return (broken + cid_chars) / total


# A scan's own OCR layer can be valid Unicode yet shredded into lone
# letters ("о т э Ф т Ф Ф ..."). Share of letter-bearing words that are a
# single character above which the layer is distrusted: measured 0.92 on
# such a page vs at most 0.20 on real documents (Russian's one-letter
# prepositions/conjunctions), so 0.5 leaves wide margin on both sides.
_OCR_FRAGMENT_RATIO = 0.5
# Below this many letter-bearing words there is too little text to judge.
_OCR_FRAGMENT_MIN_WORDS = 20


def ocr_fragment_ratio(text: str) -> float:
    """Share of `text`'s letter-bearing words that are a single character;
    0.0 when there are fewer than _OCR_FRAGMENT_MIN_WORDS such words.
    Digits/punctuation-only tokens (table numbering) never count."""
    words = [token for token in text.split() if any(c.isalpha() for c in token)]
    if len(words) < _OCR_FRAGMENT_MIN_WORDS:
        return 0.0
    return sum(1 for word in words if len(word) == 1) / len(words)


def text_layer_is_garbled(page: Any) -> bool:
    """True when the page HAS a text layer (see has_text_layer) but it is
    not usable text: mostly broken-encoding characters (a font with no or a
    corrupt ToUnicode CMap, see garbled_text_ratio), or a scan's OCR layer
    shredded into lone letters (see ocr_fragment_ratio). has_text_layer
    alone only counts characters, so such a page used to be extracted as
    confident garbage instead of falling back to a vision backend (see
    docgen/extract/pipeline.py)."""
    text = page.extract_text() or ""
    return garbled_text_ratio(text) > _GARBLED_TEXT_RATIO or ocr_fragment_ratio(text) > _OCR_FRAGMENT_RATIO


def _point_in_bbox(x: float, y: float, bbox: tuple) -> bool:
    x0, top, x1, bottom = bbox
    return x0 <= x <= x1 and top <= y <= bottom


# A table's outer top/bottom rules sit exactly on (or a hair outside) the
# table's own bbox edge -- give the containment check a little slack.
_TABLE_BAR_TOLERANCE_PT = 2.0


def _bar_in_bbox(bar: Dict[str, float], bbox: tuple) -> bool:
    x0, top, x1, bottom = bbox
    t = _TABLE_BAR_TOLERANCE_PT
    center_x = (bar["x0"] + bar["x1"]) / 2
    center_y = (bar["top"] + bar["bottom"]) / 2
    return x0 - t <= center_x <= x1 + t and top - t <= center_y <= bottom + t


# A horizontal gap this wide (PDF points) between two words that landed in
# the same y-band is never just normal word-spacing (even a generously
# tracked heading rarely exceeds 15-20pt between words) -- it means the
# y-clustering pass below grouped together two SEPARATE columns' content
# that only happen to sit at the same height (a document header with an
# address block on the left and payment/sender details on the right, e.g.
# the real utility-bill receipt this was tuned against, where "ЕРШОВА" at
# x1=95.8 and "Расчетный" at x0=350.8 landed in the same y-band and got
# silently concatenated into one garbled string: "...НИКОЛАЕВНА
# Расчетный период..."). Splitting on this gap doesn't reconstruct true
# side-by-side columns (docgen.builder has no such layout), but it stops
# unrelated columns' text from merging into one unreadable line -- each
# fragment becomes its own block instead, ordered top-to-bottom with the
# left fragment before the right one on a shared row (both still true to
# each fragment's own real content, just not laid out side by side).
_COLUMN_GAP_MIN_PT = 50.0


def _gap_has_blank_bar(gap_x0: float, gap_x1: float, band_top: float, band_bottom: float, blank_bars: List[Dict[str, float]]) -> bool:
    """True if a fill-in-the-blank underline (see _collect_blank_bars)
    already fills this horizontal gap on this row -- a real form's
    compound line ("«___» ________ 20__ г.        _____") can have gaps
    this wide between words that are legitimate inline blanks, not two
    separate columns' content that only happen to share a row."""
    for bar in blank_bars:
        if bar["x0"] < gap_x1 and bar["x1"] > gap_x0 and band_top - 5 <= bar["top"] <= band_bottom + 5:
            return True
    return False


def _split_line_by_column_gap(
    line: List[Dict[str, Any]], blank_bars: List[Dict[str, float]]
) -> List[List[Dict[str, Any]]]:
    ordered = sorted(line, key=lambda w: w["x0"])
    band_top = min(w["top"] for w in line)
    band_bottom = max(w["bottom"] for w in line)
    fragments: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    prev_x1 = None
    for word in ordered:
        if (
            current and prev_x1 is not None and (word["x0"] - prev_x1) > _COLUMN_GAP_MIN_PT
            and not _gap_has_blank_bar(prev_x1, word["x0"], band_top, band_bottom, blank_bars)
            # A label followed by checkbox options ("Пол:   ☐ М   ☐ Ж") is
            # one form row, however wide its gaps -- kept together and laid
            # out with tab stops instead (_line_text_and_tab_stops).
            and word["text"] not in _CHECKBOX_GLYPHS
        ):
            fragments.append(current)
            current = []
        current.append(word)
        prev_x1 = word["x1"]
    if current:
        fragments.append(current)
    return fragments


def _group_words_into_lines(
    words: List[Dict[str, Any]], blank_bars: List[Dict[str, float]]
) -> List[List[Dict[str, Any]]]:
    """Cluster words into lines by y-proximity, then left-to-right within a
    line -- pdfplumber gives individual words, not lines, when font metadata
    (needed for the heading heuristic below) is requested. A y-band whose
    words actually belong to two unrelated columns (see
    _COLUMN_GAP_MIN_PT) is split back apart into separate lines rather
    than joined into one garbled string, unless a fill-in-the-blank
    underline already accounts for the gap (_gap_has_blank_bar)."""
    ordered = sorted(words, key=lambda w: (round(w["top"], 1), w["x0"]))
    y_bands: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    band_top: Optional[float] = None
    band_bottom: Optional[float] = None
    for word in ordered:
        # A word belongs to the current line when it's within tolerance of
        # the line's FIRST word's top, or its vertical center falls inside
        # that first word's extent. Anchoring on the first word (not the
        # previous one) keeps a chain of near neighbors from drifting into
        # the next line; the center test keeps a glyph from a fallback font
        # (a "₽" whose box sits a fraction lower) on its own line.
        if current and band_top is not None:
            center = (word["top"] + word["bottom"]) / 2
            same_line = abs(word["top"] - band_top) <= _Y_TOLERANCE_PT or band_top <= center <= band_bottom
            if not same_line:
                y_bands.append(current)
                current = []
                band_top = None
        current.append(word)
        if band_top is None:
            band_top, band_bottom = word["top"], word["bottom"]
    if current:
        y_bands.append(current)

    lines: List[List[Dict[str, Any]]] = []
    for band in y_bands:
        lines.extend(_split_line_by_column_gap(band, blank_bars))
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


_CHECKBOX_GLYPHS = ("\u2610", "\u2612")
# A gap at least this wide before a checkbox option becomes a tab to the
# option's real x (see _line_text_and_tab_stops) instead of one space.
_CHECKBOX_TAB_GAP_PT = 6.0  # clearly wider than a word space (~3pt at 11pt)


def _line_text_and_tab_stops(line: List[Dict[str, Any]]) -> Tuple[str, Optional[List[float]]]:
    """The line's words joined by spaces -- except that a wide gap before
    a checkbox glyph becomes a tab, with a left tab stop at that
    checkbox's own x (PDF points from the page's left edge), so a form
    row's options keep their source columns."""
    ordered = sorted(line, key=lambda w: w["x0"])
    parts: List[str] = []
    stops: List[float] = []
    for i, word in enumerate(ordered):
        if i:
            gap = word["x0"] - ordered[i - 1]["x1"]
            if word["text"] in _CHECKBOX_GLYPHS and gap >= _CHECKBOX_TAB_GAP_PT:
                parts.append("\t")
                stops.append(round(word["x0"], 1))
            else:
                parts.append(" ")
        parts.append(word["text"])
    return "".join(parts), (stops or None)


def _line_to_block(
    line: List[Dict[str, Any]], page_index: int, modal_size: float, left_margin: float, right_edge: float
) -> TemplateBlock:
    text, tab_stops_pt = _line_text_and_tab_stops(line)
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
    alignment = _detect_alignment(x0, x1, left_margin, right_edge)
    left_indent_pt = _detect_left_indent(x0, left_margin, alignment)
    return TemplateBlock(
        type="heading" if is_heading else "paragraph",
        page_index=page_index,
        text=text,
        level=1,
        bbox=(x0, top, x1, bottom),
        font_name=font_name,
        font_size_pt=size_value,
        bold=is_bold,
        italic=is_italic,
        color_rgb=color_rgb,
        left_indent_pt=left_indent_pt,
        alignment=alignment,
        tab_stops_pt=tab_stops_pt,
    )


def _merge_same_row_right_aligned_pairs(
    blocks: List[TemplateBlock], column_split: Optional[float] = None
) -> List[TemplateBlock]:
    """A label-left/date-or-location-right line (a resume's "JSC GREENATOM
    ... Moscow, Russia", or "Senior MLE ... July 2024 - August 2026")
    lands in pdfplumber's word extraction as two unrelated same-y-band
    fragments (_split_line_by_column_gap splits any wide same-row gap, to
    correctly keep two real page columns apart) -- `_line_to_block`
    already flags the right one alone as alignment="right" via
    `_detect_alignment`. Left unmerged, each fragment becomes its own
    paragraph, so the pair renders as two STACKED lines instead of one --
    wrong position, and (repeated across a whole resume/CV) enough extra
    paragraph lines to spill a one-page source onto two.

    `blocks` is `line_blocks` in its natural extraction order: consecutive
    fragments of the same y-band land adjacent in the list already (see
    `_group_words_into_lines`), so this only needs to look at neighbors,
    not re-sort or re-bucket by row.

    Merged into one block, joined by a literal tab, with the RIGHT
    fragment's own edge as a right tab stop (docgen/builder.py adds the
    matching w:tabStop) -- not attempted for a genuine two-real-column
    page (see the compare-fill skill's "Known limitations"): that pattern
    repeats over many rows, and none of THOSE rows' right fragments are
    individually flagged right-aligned to begin with, so this narrow
    trigger doesn't fire on it."""
    merged: List[TemplateBlock] = []
    skip_next = False
    for i, block in enumerate(blocks):
        if skip_next:
            skip_next = False
            continue
        next_block = blocks[i + 1] if i + 1 < len(blocks) else None
        same_row = next_block is not None and abs(next_block.bbox[1] - block.bbox[1]) <= _Y_TOLERANCE_PT
        if (
            same_row
            and next_block.alignment == "right"
            # A right fragment starting at a detected column boundary is a
            # right-COLUMN line (_assign_side_by_side_columns places it),
            # not a right-flush date/location on a label's row.
            and not (column_split is not None and abs(next_block.bbox[0] - column_split) <= _COLUMN_X_TOLERANCE_PT)
            and block.alignment is None
            and block.text
            and next_block.text
        ):
            merged.append(
                TemplateBlock(
                    type=block.type,
                    page_index=block.page_index,
                    text=f"{block.text}\t{next_block.text}",
                    level=block.level,
                    bbox=(block.bbox[0], min(block.bbox[1], next_block.bbox[1]), next_block.bbox[2], max(block.bbox[3], next_block.bbox[3])),
                    font_name=block.font_name,
                    font_size_pt=block.font_size_pt,
                    bold=block.bold,
                    italic=block.italic,
                    color_rgb=block.color_rgb,
                    left_indent_pt=block.left_indent_pt,
                    right_tab_stop_pt=next_block.bbox[2],
                )
            )
            skip_next = True
        else:
            merged.append(block)
    return merged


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


def _table_column_widths_pt(table: Any) -> Optional[List[float]]:
    """Each column's real width in the source PDF, from pdfplumber's own
    detected column boundaries (table.columns, each a CellGroup whose bbox
    spans every cell actually placed in that column) -- without this,
    docgen/builder.py had no per-column width to work with and split the
    table evenly across all columns regardless of their real content,
    which could wrap a narrow column's real text (e.g. a receipt table's
    "Код" column) across many lines and inflate the whole table's
    rendered height enough to spill onto another page."""
    columns = table.columns
    if not columns:
        return None
    try:
        return [round(col.bbox[2] - col.bbox[0], 1) for col in columns]
    except ValueError:
        # A column with every cell None (a fully blank column in this
        # table) has no bbox to compute at all -- fall back to no widths
        # rather than a half-populated list docgen/builder.py can't use.
        return None


def _table_row_heights_pt(table: Any) -> Optional[List[float]]:
    """Each row's real height in the source PDF, from pdfplumber's own
    detected row boundaries (table.rows, each a CellGroup spanning that
    row's cells) -- the row counterpart of _table_column_widths_pt."""
    rows = table.rows
    if not rows:
        return None
    try:
        return [round(row.bbox[3] - row.bbox[1], 1) for row in rows]
    except ValueError:
        # A row with every cell None has no bbox (same case as a fully
        # blank column in _table_column_widths_pt).
        return None


def _table_border_width_pt(page: Any, table: Any) -> Optional[float]:
    """The table's most common rule thickness: stroked lines' linewidth,
    or the short side of thin filled rects (how some producers draw rules)."""
    cropped = page.crop(table.bbox)
    widths = [round(line.get("linewidth") or 0.0, 2) for line in cropped.lines if line.get("linewidth")]
    for rect in cropped.rects:
        thickness = min(rect["x1"] - rect["x0"], rect["bottom"] - rect["top"])
        if 0 < thickness <= _BLANK_BAR_MAX_HEIGHT_PT:
            widths.append(round(thickness, 2))
    return _modal(widths)


def _table_header_bold(page: Any, table: Any) -> Optional[bool]:
    """Whether most words in the table's first row use a bold font."""
    rows = table.rows
    if not rows:
        return None
    try:
        header_bbox = tuple(rows[0].bbox)
    except ValueError:
        return None
    words = page.crop(header_bbox).extract_words(extra_attrs=["fontname"])
    if not words:
        return None
    bold = sum(1 for w in words if "bold" in (w.get("fontname") or "").lower())
    return bold * 2 > len(words)


def _table_font_size_pt(page: Any, table: Any) -> Optional[float]:
    """This table's own modal font size, from the real words inside its
    bbox -- a real form/receipt routinely sets a table's text noticeably
    smaller than the surrounding body text (e.g. 6-8pt vs 11-12pt) to
    cram many narrow columns onto one row. Left unset, docgen/builder.py
    falls back to the sampler's normal body font size, which (combined
    with the table's real, narrow extracted column widths) wraps a
    header cell across roughly twice as many lines as the source needed."""
    words = page.crop(table.bbox).extract_words(extra_attrs=["size"])
    if not words:
        return None
    return _modal([round(w["size"], 1) for w in words])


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
        table_column_widths_pt=_table_column_widths_pt(table),
        table_font_size_pt=_table_font_size_pt(page, table),
        table_row_heights_pt=_table_row_heights_pt(table),
        table_header_bold=_table_header_bold(page, table),
        table_border_width_pt=_table_border_width_pt(page, table),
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
    checkbox_words, body_words = _collect_checkbox_words(page, body_words, table_bboxes, modal_size)
    body_words = body_words + checkbox_words
    # Collected before line-grouping (not after, as with the blank-bar
    # ATTACH pass just below) -- _group_words_into_lines needs to know
    # where a blank already fills a wide gap so it doesn't mistake a
    # compound line's genuinely inline blanks for a column split (see
    # _split_line_by_column_gap / _gap_has_blank_bar).
    #
    # Bars inside a found table are that table's own cell borders (a
    # horizontal rule is exactly as thin/wide as a blank underline), not
    # fill-in blanks -- the table block already reproduces them via
    # table_border_style. Left in, every row rule of a bordered table came
    # out as an extra standalone "______" paragraph after the table.
    blank_bars = [
        bar for bar in _collect_blank_bars(page)
        if not any(_bar_in_bbox(bar, bbox) for bbox in table_bboxes)
    ]
    lines = _group_words_into_lines(body_words, blank_bars)
    left_margin, right_edge = _text_margins(lines)
    column_split = _detect_column_split(
        [(min(w["x0"] for w in l), min(w["top"] for w in l), max(w["x1"] for w in l), max(w["bottom"] for w in l)) for l in lines],
        left_margin,
        _wide_gap_word_starts(lines, left_margin),
    )
    if column_split is not None:
        lines = [fragment for line in lines for fragment in _split_line_at_column(line, column_split)]

    line_blocks = [_line_to_block(line, page_index, modal_size, left_margin, right_edge) for line in lines]
    line_blocks = _merge_same_row_right_aligned_pairs(line_blocks, column_split)

    # Fill-in-the-blank underlines each attach to whichever line block sits
    # directly above it on the same visual row ("Label: ______"); a bar
    # with no line close enough above it is a standalone blank row (e.g. a
    # second blank line under a label, for a longer answer) and becomes its
    # own empty-text block so docgen.builder still renders an underline
    # there. A row with SEVERAL same-row bars (a compound line like
    # "«___» ________ 20__ г.        ______" -- day/month/year/signature,
    # each its own short rule) gets them all summed into one combined
    # trailing blank rather than only the widest one, with the rest
    # otherwise falling through to standalone rows below the line -- a
    # form's compound line rendering as 3 stray extra blank lines
    # underneath it looked far worse than one wider-than-real blank.
    attached_bar_indices: set = set()
    standalone_blanks: List[TemplateBlock] = []
    for block in line_blocks:
        candidates = [
            i for i, bar in enumerate(blank_bars)
            if i not in attached_bar_indices
            and -_BLANK_BAR_ATTACH_OVERLAP_PT <= (bar["top"] - block.bbox[3]) <= _BLANK_BAR_ATTACH_TOLERANCE_PT
            and bar["x0"] >= block.bbox[0] - _BLANK_BAR_X_OVERLAP_TOLERANCE_PT
        ]
        if not candidates:
            continue
        total_width = sum(blank_bars[i]["x1"] - blank_bars[i]["x0"] for i in candidates)
        block.trailing_blank_width_pt = round(total_width, 1)
        attached_bar_indices.update(candidates)
    for i, bar in enumerate(blank_bars):
        if i in attached_bar_indices:
            continue
        standalone_blanks.append(
            TemplateBlock(
                type="paragraph",
                page_index=page_index,
                text="",
                bbox=(bar["x0"], bar["top"], bar["x1"], bar["bottom"]),
                trailing_blank_width_pt=round(bar["x1"] - bar["x0"], 1),
                # A second blank row under an indented label (e.g. the
                # continuation line under "от ______") starts at the same
                # x as that label's own blank, not at the page margin --
                # without this it renders flush left while the label above
                # it sits indented, visibly splitting what should be one
                # continuous field.
                left_indent_pt=_detect_left_indent(bar["x0"], left_margin, None),
            )
        )

    entries: List[tuple] = []  # (top, TemplateBlock)
    for block in line_blocks:
        entries.append((block.bbox[1], block))
    for block in standalone_blanks:
        entries.append((block.bbox[1], block))
    for table in tables:
        block = _table_to_block(table, page_index, page)
        entries.append((block.bbox[1], block))
    for image in page.images:
        # Positioned like a text line: centered/right-flush, or indented
        # from the margin -- a letterhead logo is routinely centered.
        image_alignment = _detect_alignment(image["x0"], image["x1"], left_margin, right_edge)
        block = TemplateBlock(
            type="image",
            page_index=page_index,
            bbox=(image["x0"], image["top"], image["x1"], image["bottom"]),
            alignment=image_alignment,
            left_indent_pt=_detect_left_indent(image["x0"], left_margin, image_alignment),
        )
        entries.append((block.bbox[1], block))

    entries.sort(key=lambda pair: pair[0])
    final_blocks = [block for _, block in entries]
    _assign_side_by_side_columns(final_blocks, left_margin, column_split)
    final_blocks = _merge_row_fragments(final_blocks, column_split)
    final_blocks = _merge_wrapped_lines(final_blocks, right_edge)
    _assign_space_before(final_blocks)
    return final_blocks
