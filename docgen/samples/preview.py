"""
Optional visual-QA helper: renders a .docx to a .png so a generated
document can be eyeballed without opening Word/LibreOffice.

Requires `mammoth` and `playwright` (with its Chromium browser installed)
-- neither is a hard dependency of docgen, since this is a development/QA
convenience, not something docgen.fill itself needs. Install with:

    pip install mammoth playwright
    playwright install chromium

CAVEAT -- this is an approximation, not a faithful Word/LibreOffice
render: mammoth converts .docx to *semantic* HTML and deliberately drops
most direct/inline formatting that isn't a named paragraph style, and the
browser's own default stylesheet fills the gap with whatever IT thinks a
<h1> or bare <p> should look like -- not what the .docx actually says.
_inject_paragraph_styling patches this back in from the real .docx via
python-docx: paragraph alignment, left-indent, space-before (mammoth drops
all three), and now also each paragraph's real font-size/font-family/
color/bold/italic (previously left to the browser's per-tag defaults,
which is exactly why a "Heading N"-styled label previously rendered
noticeably BIGGER than body text even when the .docx has both at the same
14pt -- <h1> in a bare browser stylesheet is just always bigger). The
page's own width and real per-side margins (`render_preview_png` reads
`doc.sections[0]`) replace a fixed symmetric padding box too, since a
real document's margins are rarely symmetric and a right-aligned block
flush to the real right margin looked short of the edge under the old
fixed box. Run underline still goes through mammoth's "u => u" style_map
(see render_preview_png) since mammoth already handles that one natively.
Still NOT preserved:
  - table width (`w:tblW`) -- a table will look full-width in the PNG
    preview regardless of what's actually stored in the .docx;
  - cell-level styling inside a table (only top-level body paragraphs are
    corrected, see _inject_paragraph_styling's docstring).
To verify either of the above, inspect the .docx's OOXML directly (e.g.
via python-docx) or open it in an actual Word/LibreOffice install --
don't trust this preview for those two.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

# HTML parsers collapse a run of plain spaces to a single space while
# building the DOM -- not just at render time -- so a fill-in-blank run
# (docgen/builder.py::_add_trailing_blank_run writes plain spaces) would
# lose its width the moment BeautifulSoup parses it, before the `u {
# white-space: pre }` CSS rule ever gets a chance to matter. Swap those
# spaces for U+00A0 (non-breaking space), which no HTML parser collapses,
# right after mammoth hands back its HTML and before anything parses it.
_SPACE_RUN_INSIDE_U_TAG = re.compile(r"(<u>)( +)(</u>)")


def _preserve_blank_run_whitespace(html_fragment: str) -> str:
    return _SPACE_RUN_INSIDE_U_TAG.sub(lambda m: m.group(1) + " " * len(m.group(2)) + m.group(3), html_fragment)

# WD_ALIGN_PARAGRAPH's underlying int values -> the CSS that reproduces
# them; None (LEFT) is omitted since it's the browser's default anyway and
# leaving it unset avoids overriding the surrounding block's own styling.
_ALIGNMENT_CSS = {1: "center", 2: "right", 3: "justify"}

# Fonts docgen/style.py's DEFAULT_FONTS actually uses -> a CSS font stack.
# Metric-compatible substitutes (Liberation Serif/Sans/Mono, the same ones
# LibreOffice itself substitutes Times New Roman/Arial/Courier New with by
# default) go FIRST, not last -- this dev sandbox has neither Times New
# Roman nor Georgia installed (`fc-list`), so without them the browser
# fell through past the named font entirely to a wider ungrelated serif,
# and a line laid out flush to its real available width in the source PDF
# (Times New Roman's actual metrics) wrapped in the preview that wouldn't
# wrap in the real .docx (Word/LibreOffice, using Times New Roman or its
# own Liberation Serif substitute, both narrower). DejaVu Sans is the
# closest installed match for Verdana/Tahoma, though not metric-identical
# the way Liberation is for the three below it.
_FONT_FAMILY_CSS = {
    "times new roman": "'Liberation Serif', 'Times New Roman', Georgia, serif",
    "georgia": "'Liberation Serif', Georgia, serif",
    "cambria": "'Liberation Serif', Cambria, Georgia, serif",
    "calibri": "'Liberation Sans', Calibri, Arial, sans-serif",
    "verdana": "'DejaVu Sans', Verdana, sans-serif",
    "tahoma": "'DejaVu Sans', Tahoma, sans-serif",
    "courier new": "'Liberation Mono', 'Courier New', monospace",
    "arial": "'Liberation Sans', Arial, sans-serif",
}


def _font_family_css(font_name: Optional[str]) -> Optional[str]:
    if not font_name:
        return None
    return _FONT_FAMILY_CSS.get(font_name.lower(), f'"{font_name}", sans-serif')


def _px_from_pt(pt: float) -> float:
    return round(pt * 96 / 72, 1)


def _inject_paragraph_styling(html_fragment: str, docx_path: Path) -> str:
    """mammoth drops `w:jc` (alignment), `w:ind` (left-indent), and
    `w:spacing` (space-before) entirely, and never carries a run's real
    font-size/font-family/color/weight/style into the HTML either --
    browser defaults for whatever tag mammoth happened to emit (`<h1>`,
    bare `<p>`, `<strong>`) fill the gap instead, which is exactly why a
    14pt bold "Heading N" label used to render visibly BIGGER than 14pt
    body text in the old preview. Reads all of it back off the real
    .docx via python-docx and stamps matching inline CSS onto each
    top-level HTML block (using its first run as representative -- every
    run in a docgen-built paragraph shares the same override per
    docgen/builder.py::_style_run), by *position*: mammoth emits one
    p/h1-h6 tag per top-level body paragraph, in the same order
    python-docx's `Document.paragraphs` lists them, as long as nothing
    else (a table, a list) is interleaved at the top level. When that
    count doesn't match (a table or list block is present), this bails
    out and returns the HTML unchanged rather than mismatching a
    property to the wrong paragraph -- silently wrong styling would be
    worse than the pre-existing "looks like generic browser text"
    caveat."""
    from bs4 import BeautifulSoup
    from docx import Document

    doc = Document(str(docx_path))
    paragraphs = doc.paragraphs
    soup = BeautifulSoup(html_fragment, "html.parser")
    top_level_text_tags = [el for el in soup.contents if getattr(el, "name", None) in
                            ("p", "h1", "h2", "h3", "h4", "h5", "h6")]
    if len(top_level_text_tags) != len(paragraphs):
        return html_fragment
    for tag, paragraph in zip(top_level_text_tags, paragraphs):
        declarations = []
        css = _ALIGNMENT_CSS.get(int(paragraph.alignment)) if paragraph.alignment is not None else None
        if css:
            declarations.append(f"text-align:{css}")
        left_indent = paragraph.paragraph_format.left_indent
        if left_indent is not None:
            declarations.append(f"margin-left:{left_indent.pt}pt")
        space_before = paragraph.paragraph_format.space_before
        if space_before is not None:
            declarations.append(f"margin-top:{space_before.pt}pt")

        run = paragraph.runs[0] if paragraph.runs else None
        if run is not None:
            if run.font.size is not None:
                declarations.append(f"font-size:{run.font.size.pt}pt")
            family = _font_family_css(run.font.name)
            if family:
                declarations.append(f"font-family:{family}")
            if run.font.color is not None and run.font.color.type is not None:
                declarations.append(f"color:#{run.font.color.rgb}")
            declarations.append(f"font-weight:{'bold' if run.font.bold else 'normal'}")
            declarations.append(f"font-style:{'italic' if run.font.italic else 'normal'}")

        if declarations:
            tag["style"] = ";".join(declarations)
    return str(soup)


_HTML_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<style>
body {{ width: {page_width_px}px; margin: 20px auto; font-family: Georgia, serif; font-size: 14px;
       border: 1px solid #ccc; box-sizing: border-box;
       padding: {margin_top_px}px {margin_right_px}px {margin_bottom_px}px {margin_left_px}px; }}
table {{ border-collapse: collapse; }}
td, th {{ border: 1px solid #999; padding: 4px 8px; }}
/* A fill-in-blank run is a run of plain spaces (see docgen/builder.py::
   _add_trailing_blank_run) -- HTML collapses runs of whitespace to a
   single space by default, which would make an underlined blank
   invisible. white-space:pre keeps every space, so the underline
   actually shows at roughly its real width. */
u {{ white-space: pre; }}
/* The browser's own default p/h1-h6 top/bottom margins would otherwise
   stack on top of the margin-top _inject_paragraph_styling sets from the
   real extracted space_before -- zero them here so that injected value is
   the ONLY vertical gap between blocks, matching what the .docx itself
   actually specifies (space_after is always forced to 0 alongside an
   extracted space_before -- see docgen/builder.py::_style_paragraph_format). */
p, h1, h2, h3, h4, h5, h6 {{ margin: 0; font-size: inherit; font-weight: normal; }}
</style></head><body>{body}</body></html>"""


def _page_box_css(docx_path: Path) -> dict:
    """The real page width and per-side margins (docx/section, i.e. the
    .docx's own actual page geometry -- see docgen/extract/pdf_layout.py::
    compute_page_geometry for where a filled document's margins came
    from) in CSS pixels, so the preview's content box has the source
    document's real (usually asymmetric) proportions instead of a fixed
    symmetric guess -- a right-aligned block flush to a real 42pt right
    margin looked short of the edge under the old fixed 60px-both-sides
    padding, since the real left margin here is 56.6pt, not 60."""
    from docx import Document

    section = Document(str(docx_path)).sections[0]
    return {
        "page_width_px": _px_from_pt(section.page_width.pt),
        "margin_top_px": _px_from_pt(section.top_margin.pt),
        "margin_bottom_px": _px_from_pt(section.bottom_margin.pt),
        "margin_left_px": _px_from_pt(section.left_margin.pt),
        "margin_right_px": _px_from_pt(section.right_margin.pt),
    }


def render_preview_png(docx_path: Path, out_png_path: Path, chromium_executable: str = "/opt/pw-browsers/chromium-1194/chrome-linux/chrome") -> None:
    """Convert `docx_path` to HTML (mammoth) and screenshot it (headless
    Chromium via playwright) into `out_png_path`. `chromium_executable`
    defaults to this project's dev-container path; pass your own if
    playwright's default `chromium.launch()` resolves correctly on your
    machine instead (no explicit executable_path needed in that case --
    pass chromium_executable=None)."""
    try:
        import mammoth
    except ImportError as exc:
        raise RuntimeError("render_preview_png requires 'mammoth' -- pip install mammoth") from exc
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("render_preview_png requires 'playwright' -- pip install playwright && playwright install chromium") from exc

    with open(docx_path, "rb") as f:
        # "u => u" -- mammoth otherwise drops underline entirely; every
        # other direct-formatting caveat in this module's docstring still
        # applies (mammoth has no equivalent style_map rule for any of
        # them, hence _inject_paragraph_styling doing the rest).
        result = mammoth.convert_to_html(f, style_map="u => u")
    body_html = _inject_paragraph_styling(_preserve_blank_run_whitespace(result.value), docx_path)
    html_path = out_png_path.with_suffix(".html")
    html_path.write_text(_HTML_TEMPLATE.format(body=body_html, **_page_box_css(docx_path)), encoding="utf-8")

    with sync_playwright() as p:
        launch_kwargs = {"executable_path": chromium_executable} if chromium_executable else {}
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": 900, "height": 1300})
        page.goto(f"file://{html_path.resolve()}")
        page.screenshot(path=str(out_png_path), full_page=True)
        browser.close()
