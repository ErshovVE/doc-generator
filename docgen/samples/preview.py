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
most direct/inline formatting that isn't a named paragraph style. Four of
the properties that used to be silently dropped -- paragraph alignment,
left-indent, space-before, and run underline -- are now patched back in
(see _inject_paragraph_alignment and the "u => u" style_map below), since
docgen.fill relies on all four to reproduce a real form's actual layout.
Still NOT preserved:
  - table width (`w:tblW`) -- a table will look full-width in the PNG
    preview regardless of what's actually stored in the .docx;
  - cell-level alignment inside a table (only top-level body paragraphs
    are corrected, see _inject_paragraph_alignment's docstring);
  - run color -- every run renders in the browser's default black;
  - heading font size when no named "Heading N" paragraph style is set
    (docgen.builder styles headings via direct run formatting, not named
    styles) -- headings render as plain paragraphs in the PNG.
To verify any of the above, inspect the .docx's OOXML directly (e.g. via
python-docx) or open it in an actual Word/LibreOffice install -- don't
trust this preview for those properties.
"""
from __future__ import annotations

import re
from pathlib import Path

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


def _inject_paragraph_alignment(html_fragment: str, docx_path: Path) -> str:
    """mammoth drops `w:jc` (paragraph alignment) and `w:ind` (left-indent)
    entirely -- read both back off the real .docx via python-docx and stamp
    matching inline CSS onto each top-level HTML block, by *position*:
    mammoth emits one p/h1-h6 tag per top-level body paragraph, in the same
    order python-docx's `Document.paragraphs` lists them, as long as
    nothing else (a table, a list) is interleaved at the top level. When
    that count doesn't match (a table or list block is present), this
    bails out and returns the HTML unchanged rather than mismatching a
    property to the wrong paragraph -- silently wrong positioning would be
    worse than the pre-existing "everything looks left-aligned,
    unindented" caveat."""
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
        if declarations:
            tag["style"] = ";".join(declarations)
    return str(soup)

_HTML_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<style>
body {{ width: 816px; margin: 40px auto; font-family: Georgia, serif; font-size: 14px;
       border: 1px solid #ccc; padding: 60px; }}
table {{ border-collapse: collapse; }}
td, th {{ border: 1px solid #999; padding: 4px 8px; }}
/* A fill-in-blank run is a run of plain spaces (see docgen/builder.py::
   _add_trailing_blank_run) -- HTML collapses runs of whitespace to a
   single space by default, which would make an underlined blank
   invisible. white-space:pre keeps every space, so the underline
   actually shows at roughly its real width. */
u {{ white-space: pre; }}
/* The browser's own default p/h1-h6 top/bottom margins would otherwise
   stack on top of the margin-top _inject_paragraph_alignment sets from
   the real extracted space_before -- zero them here so that injected
   value is the ONLY vertical gap between blocks, matching what the
   .docx itself actually specifies (space_after is always forced to 0
   alongside an extracted space_before -- see docgen/builder.py::
   _style_paragraph_format). */
p, h1, h2, h3, h4, h5, h6 {{ margin: 0; }}
</style></head><body>{body}</body></html>"""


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
        # applies (mammoth has no equivalent style_map rule for alignment,
        # hence _inject_paragraph_alignment doing that one separately).
        result = mammoth.convert_to_html(f, style_map="u => u")
    body_html = _inject_paragraph_alignment(_preserve_blank_run_whitespace(result.value), docx_path)
    html_path = out_png_path.with_suffix(".html")
    html_path.write_text(_HTML_TEMPLATE.format(body=body_html), encoding="utf-8")

    with sync_playwright() as p:
        launch_kwargs = {"executable_path": chromium_executable} if chromium_executable else {}
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": 900, "height": 1300})
        page.goto(f"file://{html_path.resolve()}")
        page.screenshot(path=str(out_png_path), full_page=True)
        browser.close()
