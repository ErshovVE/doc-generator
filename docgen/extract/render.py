"""
PDF -> per-page PNG rendering, via pypdfium2 called directly.

pdfplumber's own page.to_image() is itself backed by pypdfium2 (pdfplumber
hard-depends on pypdfium2>=5.9.0) -- this calls it directly rather than
through that wrapper, for explicit control over scale/rotation and so
render behavior doesn't depend on how a given pdfplumber version happens to
expose that control.
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

import pypdfium2 as pdfium
from PIL import Image

from .schema import TemplatePage


def render_pages(pdf_path: Path, out_dir: Optional[Path], dpi: int = 200) -> Tuple[List[TemplatePage], List[Image.Image]]:
    """Rasterize every page to a PIL Image (always, in memory -- the
    pipeline needs these for the vision-backend fallback on pages with no
    text layer, regardless of whether --save-renders was passed) and,
    when `out_dir` is given, also persist each as a PNG for manual QA.

    Returns (pages, images) -- same length and order, images[i] is the
    in-memory rasterization backing pages[i]."""
    pdf = pdfium.PdfDocument(str(pdf_path))
    pages: List[TemplatePage] = []
    images: List[Image.Image] = []
    try:
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
        for index, page in enumerate(pdf):
            width_pt, height_pt = page.get_size()
            # pypdfium2 does not auto-apply a page's own /Rotate entry --
            # a page authored landscape-via-rotation-flag (common from
            # scanners) renders upside-down/sideways without this.
            rotation = page.get_rotation()
            bitmap = page.render(scale=dpi / 72, rotation=rotation)
            image = bitmap.to_pil()
            render_path: Optional[Path] = None
            if out_dir is not None:
                render_path = out_dir / f"page_{index:03d}.png"
                image.save(render_path)
            images.append(image)
            pages.append(
                TemplatePage(
                    index=index,
                    width_pt=width_pt,
                    height_pt=height_pt,
                    dpi=dpi,
                    render_path=str(render_path) if render_path else None,
                )
            )
    finally:
        # pypdfium2 holds a native PDFium document handle, not just a Python
        # file object -- letting it get garbage-collected instead of closed
        # explicitly is a known source of intermittent native crashes.
        pdf.close()
    return pages, images


def pdf_point_to_pixel(x: float, y: float, page_height_pt: float, dpi: int) -> Tuple[float, float]:
    """PDF origin is bottom-left, image origin is top-left -- see
    docs/research-synthetic-document-generation.html section 04."""
    scale = dpi / 72
    return x * scale, (page_height_pt - y) * scale
