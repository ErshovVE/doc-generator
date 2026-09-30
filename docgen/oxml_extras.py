"""
Low-level OOXML helpers for things python-docx's high-level API doesn't
expose: per-side cell/table borders (including hiding a border entirely),
cell shading, and page size/orientation as one consistent operation.

Elements are inserted at their schema-correct position within tcPr/tblPr
(see _TCPR_ORDER / _TBLPR_ORDER) rather than blindly appended. Word and
LibreOffice both tolerate out-of-order children in practice, but staying
schema-correct avoids "this document needs repair" prompts in stricter
consumers, and costs only a few lines here.
"""
from __future__ import annotations

from typing import Optional, Tuple

from docx.enum.section import WD_ORIENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Mm

RGB = Tuple[int, int, int]

# EMU-based Cm() doesn't apply to dxa (twentieths-of-a-point) units used by
# w:tcMar/w:pgMar/etc; 1 inch = 1440 dxa = 2.54 cm.
_DXA_PER_CM = 1440 / 2.54


def rgb_to_hex(rgb: RGB) -> str:
    # `rgb` is a tuple everywhere colors are defined in Python (docgen/style.py
    # defaults), but YAML has no tuple syntax -- a palette loaded from
    # config.yaml gives a list here instead, which %-formatting rejects for
    # multiple placeholders. Coerce rather than requiring config.py to know
    # about this.
    r, g, b = rgb
    return "%02X%02X%02X" % (r, g, b)


_TCPR_ORDER = [
    qn(t)
    for t in (
        "w:cnfStyle", "w:tcW", "w:gridSpan", "w:hMerge", "w:vMerge",
        "w:tcBorders", "w:shd", "w:noWrap", "w:tcMar", "w:textDirection",
        "w:tcFitText", "w:vAlign", "w:hideMark",
    )
]

_TBLPR_ORDER = [
    qn(t)
    for t in (
        "w:tblStyle", "w:tblpPr", "w:tblOverlap", "w:bidiVisual",
        "w:tblStyleRowBandSize", "w:tblStyleColBandSize", "w:tblW", "w:jc",
        "w:tblCellSpacing", "w:tblInd", "w:tblBorders", "w:shd",
        "w:tblLayout", "w:tblCellMar", "w:tblLook",
    )
]

# CT_SectPr child order (ECMA-376) -- matters because w:pgBorders must come
# before w:cols, both inserted by different features (page borders,
# multi-column layout) that don't otherwise know about each other.
_SECTPR_ORDER = [
    qn(t)
    for t in (
        "w:headerReference", "w:footerReference", "w:footnotePr", "w:endnotePr",
        "w:type", "w:pgSz", "w:pgMar", "w:paperSrc", "w:pgBorders", "w:lnNumType",
        "w:pgNumType", "w:cols", "w:formProt", "w:vAlign", "w:noEndnote",
        "w:titlePg", "w:textDirection", "w:bidi", "w:rtlGutter", "w:docGrid",
    )
]

# CT_PPr child order, as far as the elements this module touches -- pBdr
# has to land before spacing/ind/jc, which python-docx's own paragraph_format
# API may have already created.
_PPR_ORDER = [
    qn(t)
    for t in (
        "w:pStyle", "w:keepNext", "w:keepLines", "w:pageBreakBefore", "w:framePr",
        "w:widowControl", "w:numPr", "w:suppressLineNumbers", "w:pBdr", "w:shd",
        "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap",
        "w:overflowPunct", "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN",
        "w:bidi", "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind",
        "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc",
        "w:textDirection", "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl",
        "w:rPr",
    )
]


def _insert_in_order(parent, child, order) -> None:
    if child.tag in order:
        child_idx = order.index(child.tag)
        for existing in parent:
            if existing.tag in order and order.index(existing.tag) > child_idx:
                existing.addprevious(child)
                return
    parent.append(child)


def _get_or_add(parent, tag: str, order) -> "OxmlElement":
    existing = parent.find(qn(tag))
    if existing is not None:
        return existing
    el = OxmlElement(tag)
    _insert_in_order(parent, el, order)
    return el


# --------------------------------------------------------------------------
# shading
# --------------------------------------------------------------------------

def set_cell_shading(cell, rgb: RGB) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = _get_or_add(tc_pr, "w:shd", _TCPR_ORDER)
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), rgb_to_hex(rgb))


def set_table_width_fixed_dxa(table, total_width_pt: float) -> None:
    """Like set_table_width_full, but for a table whose real per-column
    widths are already known (docgen/builder.py sets those, plus
    autofit=False/w:tblLayout type="fixed", right before calling this) --
    `w:tblW w:type="dxa"` with the exact absolute width instead of
    `type="pct" w:w="5000"` (100% of the container).

    Mixing a percentage-of-container tblW with a fixed w:tblLayout and
    absolute per-column widths is exactly the kind of ambiguous case Word
    and LibreOffice don't agree on: confirmed by opening a real generated
    .docx in LibreOffice with that combination, which silently fell back
    to evenly splitting the columns again -- the real per-column widths
    were correctly written (verified straight from the XML) but never
    rendered. An absolute `dxa` width matching the sum of the real
    columns removes the ambiguity: nothing here is relative to the page
    anymore, so there is nothing left for the two renderers to disagree
    about."""
    tbl_pr = table._tbl.tblPr
    tbl_w = _get_or_add(tbl_pr, "w:tblW", _TBLPR_ORDER)
    tbl_w.set(qn("w:type"), "dxa")
    tbl_w.set(qn("w:w"), str(round(total_width_pt * 20)))  # dxa = twentieths of a point


def set_table_indent_zero(table) -> None:
    """Pin the table's left edge exactly to the text margin (`w:tblInd` 0,
    zero default cell margins).
    Without it Word/LibreOffice shift a table left by its default cell
    padding so cell TEXT lines up with the margin -- which, for a layout
    table whose cell margins are already zero, pushes the text a few
    points left of where the surrounding paragraphs start."""
    tbl_pr = table._tbl.tblPr
    tbl_ind = _get_or_add(tbl_pr, "w:tblInd", _TBLPR_ORDER)
    tbl_ind.set(qn("w:w"), "0")
    tbl_ind.set(qn("w:type"), "dxa")
    # The table-level default cell margins too: LibreOffice measures
    # tblInd to the first cell's TEXT using these defaults (108 twips left
    # unless set), regardless of the per-cell tcMar overrides.
    cell_mar = _get_or_add(tbl_pr, "w:tblCellMar", _TBLPR_ORDER)
    for side in ("top", "left", "bottom", "right"):
        el = cell_mar.find(qn(f"w:{side}"))
        if el is None:
            el = OxmlElement(f"w:{side}")
            cell_mar.append(el)
        el.set(qn("w:w"), "0")
        el.set(qn("w:type"), "dxa")


def set_table_width_full(table) -> None:
    """python-docx's Document.add_table()/_Cell.add_table() always write
    `w:tblW w:type="auto" w:w="0"` (see docx.oxml.table.CT_Tbl._tbl_xml) --
    i.e. "size the table to its content" -- regardless of the evenly-split
    w:tblGrid column widths it also writes. Word/LibreOffice then render the
    table squeezed to its narrowest content width and left-aligned, not
    stretched across the page/cell, however wide w:tblGrid claims the
    columns are. `w:type="pct" w:w="5000"` (5000 fiftieths-of-a-percent =
    100%) makes the table fill its container's full available width
    instead -- the page's content width for a top-level table, or the
    parent cell's width for a nested one -- without needing to know that
    width in absolute units."""
    tbl_pr = table._tbl.tblPr
    tbl_w = _get_or_add(tbl_pr, "w:tblW", _TBLPR_ORDER)
    tbl_w.set(qn("w:type"), "pct")
    tbl_w.set(qn("w:w"), "5000")


# --------------------------------------------------------------------------
# borders
# --------------------------------------------------------------------------

def _set_border_side(borders_el, side: str, val: str = "single", sz: int = 8, color: str = "000000", space: int = 0) -> None:
    tag = f"w:{side}"
    el = borders_el.find(qn(tag))
    if el is None:
        el = OxmlElement(tag)
        borders_el.append(el)
    el.set(qn("w:val"), val)
    el.set(qn("w:sz"), str(sz))
    el.set(qn("w:space"), str(space))
    el.set(qn("w:color"), color)


def set_cell_borders(cell, **sides: Optional[dict]) -> None:
    """sides: side name ("top"/"left"/"bottom"/"right"/"insideH"/"insideV")
    -> {"val", "sz", "color"} dict, or None to hide that side entirely."""
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_borders = _get_or_add(tc_pr, "w:tcBorders", _TCPR_ORDER)
    for side, spec in sides.items():
        if spec is None:
            _set_border_side(tc_borders, side, val="nil", sz=0, color="auto")
        else:
            _set_border_side(tc_borders, side, **spec)


def set_table_borders(table, **sides: Optional[dict]) -> None:
    tbl_pr = table._tbl.tblPr
    tbl_borders = _get_or_add(tbl_pr, "w:tblBorders", _TBLPR_ORDER)
    for side, spec in sides.items():
        if spec is None:
            _set_border_side(tbl_borders, side, val="nil", sz=0, color="auto")
        else:
            _set_border_side(tbl_borders, side, **spec)


def border_spec(style: str, width_pt: float, color: RGB) -> dict:
    """Build a **kwargs-ready border spec. `width_pt` is converted to the
    OOXML `sz` unit (eighths of a point)."""
    return {"val": style, "sz": max(2, round(width_pt * 8)), "color": rgb_to_hex(color)}


# --------------------------------------------------------------------------
# page geometry
# --------------------------------------------------------------------------

_PAGE_SIZES_PORTRAIT = {
    "A4": (Mm(210), Mm(297)),
    "A3": (Mm(297), Mm(420)),
    "Letter": (Inches(8.5), Inches(11)),
}


def configure_page(section, size_name: str, orientation: str) -> None:
    """Set page size and orientation together -- python-docx's `.orientation`
    setter does NOT swap page_width/page_height for you, so doing these two
    separately is a common source of a landscape page with portrait
    dimensions still set."""
    width, height = _PAGE_SIZES_PORTRAIT[size_name]
    if orientation == "landscape":
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width, section.page_height = height, width
    else:
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width, section.page_height = width, height


def set_columns(section, n_cols: int, space_cm: float = 1.25) -> None:
    sect_pr = section._sectPr
    cols = _get_or_add(sect_pr, "w:cols", _SECTPR_ORDER)
    cols.set(qn("w:num"), str(n_cols))
    cols.set(qn("w:space"), str(round(space_cm * _DXA_PER_CM)))


def set_page_border(section, spec: dict) -> None:
    sect_pr = section._sectPr
    pg_borders = _get_or_add(sect_pr, "w:pgBorders", _SECTPR_ORDER)
    pg_borders.set(qn("w:offsetFrom"), "page")
    for side in ("top", "left", "bottom", "right"):
        _set_border_side(pg_borders, side, **spec)


# --------------------------------------------------------------------------
# paragraph-level extras
# --------------------------------------------------------------------------

def set_paragraph_border(paragraph, spec: dict, sides=("top", "left", "bottom", "right")) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = _get_or_add(p_pr, "w:pBdr", _PPR_ORDER)
    for side in sides:
        _set_border_side(p_bdr, side, **spec)


def add_field(paragraph, instr: str) -> None:
    """Insert a Word field (updates when opened in Word/LibreOffice -- the
    literal text isn't computed here, it's the three-part fldChar/
    instrText/fldChar field-code structure Word itself would generate)."""
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr_el = OxmlElement("w:instrText")
    instr_el.set(qn("xml:space"), "preserve")
    instr_el.text = instr
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr_el)
    run._r.append(end)


def add_page_number_field(paragraph) -> None:
    add_field(paragraph, "PAGE")


def add_total_pages_field(paragraph) -> None:
    add_field(paragraph, "NUMPAGES")


# --------------------------------------------------------------------------
# cell margins
# --------------------------------------------------------------------------

def set_cell_margins(cell, top_cm: float, bottom_cm: float, left_cm: float, right_cm: float) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = _get_or_add(tc_pr, "w:tcMar", _TCPR_ORDER)
    for side, value_cm in (("top", top_cm), ("bottom", bottom_cm), ("left", left_cm), ("right", right_cm)):
        el = tc_mar.find(qn(f"w:{side}"))
        if el is None:
            el = OxmlElement(f"w:{side}")
            tc_mar.append(el)
        el.set(qn("w:w"), str(round(value_cm * _DXA_PER_CM)))
        el.set(qn("w:type"), "dxa")
