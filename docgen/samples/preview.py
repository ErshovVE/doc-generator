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
most direct/inline formatting that isn't a named paragraph style. In
particular it does NOT preserve:
  - table width (`w:tblW`) -- a table will look full-width in the PNG
    preview regardless of what's actually stored in the .docx;
  - paragraph/cell alignment (`w:jc`) -- everything renders left-aligned
    in the PNG preview even when the .docx has CENTER/JUSTIFY set;
  - heading font size when no named "Heading N" paragraph style is set
    (docgen.builder styles headings via direct run formatting, not named
    styles) -- headings render as plain paragraphs in the PNG.
To verify any of the above, inspect the .docx's OOXML directly (e.g. via
python-docx) or open it in an actual Word/LibreOffice install -- don't
trust this preview for those properties.
"""
from __future__ import annotations

from pathlib import Path

_HTML_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<style>
body {{ width: 816px; margin: 40px auto; font-family: Georgia, serif; font-size: 14px;
       border: 1px solid #ccc; padding: 60px; }}
table {{ border-collapse: collapse; }}
td, th {{ border: 1px solid #999; padding: 4px 8px; }}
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
        result = mammoth.convert_to_html(f)
    html_path = out_png_path.with_suffix(".html")
    html_path.write_text(_HTML_TEMPLATE.format(body=result.value), encoding="utf-8")

    with sync_playwright() as p:
        launch_kwargs = {"executable_path": chromium_executable} if chromium_executable else {}
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": 900, "height": 1300})
        page.goto(f"file://{html_path.resolve()}")
        page.screenshot(path=str(out_png_path), full_page=True)
        browser.close()
