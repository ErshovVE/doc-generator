"""
Alternative to preview.py's mammoth+Chromium approximation: converts a
.docx to PDF via a real headless LibreOffice (the same engine that
actually renders the OOXML, not an HTML/CSS guess at it) and rasterizes
every PDF page with pdfplumber -- the exact same rasterizer
compare_to_source.py already uses for the source PDF's own original.png,
so both sides of a side-by-side comparison go through the same renderer
family instead of two different ones (pdfplumber's own PDF rendering vs.
mammoth's semantic-HTML approximation, which drops most direct
formatting -- see preview.py's module docstring).

    from pathlib import Path
    from docgen.samples.render_via_libreoffice import render_docx_png_via_libreoffice
    render_docx_png_via_libreoffice(Path("filled.docx"), Path("generated.png"))

Requires a LibreOffice install (`soffice`) -- same as docgen.convert; see
that module's SOFFICE_PATH / find_soffice() docs for how it's located.
Multi-page documents are stacked vertically into one PNG, matching how
compare_to_source.py's generated.png already behaves for the mammoth
renderer (see .claude/commands/compare-fill.md's "Multi-page source"
note).
"""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import List, Optional

import pdfplumber
from PIL import Image

from ..convert import convert_docx_to_pdf, find_soffice

_RENDER_RESOLUTION_DPI = 150
_PAGE_GAP_PX = 20


def _stack_pages_vertically(pages: List[Image.Image], gap: int = _PAGE_GAP_PX) -> Image.Image:
    width = max(page.width for page in pages)
    total_height = sum(page.height for page in pages) + gap * (len(pages) - 1)
    canvas = Image.new("RGB", (width, total_height), "white")
    y = 0
    for page in pages:
        # Center a narrower page instead of left-aligning it -- matters for
        # a document that mixes portrait and landscape pages, where a
        # narrower page shouldn't look shifted relative to the others.
        x = (width - page.width) // 2
        canvas.paste(page, (x, y))
        y += page.height + gap
    return canvas


def render_docx_png_via_libreoffice(
    docx_path: Path,
    out_png_path: Path,
    soffice_path: Optional[str] = None,
    resolution: int = _RENDER_RESOLUTION_DPI,
) -> None:
    soffice_path = soffice_path or find_soffice()
    if not soffice_path:
        raise RuntimeError(
            "render_docx_png_via_libreoffice requires LibreOffice (soffice) -- "
            "install it, or set SOFFICE_PATH, then retry"
        )

    with tempfile.TemporaryDirectory() as tmp_dir:
        pdf_path = convert_docx_to_pdf(docx_path, Path(tmp_dir), soffice_path)
        with pdfplumber.open(str(pdf_path)) as pdf:
            page_images = [page.to_image(resolution=resolution).original for page in pdf.pages]

    if not page_images:
        raise RuntimeError(f"LibreOffice produced a PDF with zero pages for: {docx_path}")

    combined = page_images[0] if len(page_images) == 1 else _stack_pages_vertically(page_images)
    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    combined.save(str(out_png_path))
