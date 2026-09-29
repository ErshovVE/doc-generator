"""
Orchestrates docgen.extract: render -> native-layout-or-vision-backend ->
classify -> assemble one TemplateDocument, and write it out as YAML.

    from docgen.extract.pipeline import extract_template, write_template
    doc = extract_template(Path("contract.pdf"), screenshots=[], vision_backend_name="none")
    write_template(doc, Path("templates/contract_v1.yaml"))
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import pdfplumber
import yaml
from PIL import Image

from .classify import classify_text
from .pdf_layout import (
    KNOWN_PAGE_SIZES_PT,
    compute_page_geometry,
    extract_page_blocks,
    has_text_layer,
    text_layer_is_garbled,
)
from .llm_text_backend import LLMTextBackend
from .render import render_pages
from .schema import TemplateBlock, TemplateDocument, TemplatePage
from .vision_backends import get_vision_backend


def _classify_block_in_place(block: TemplateBlock) -> None:
    if block.text:
        block.slots = classify_text(block.text)
    if block.table_rows:
        for row in block.table_rows:
            for cell in row:
                cell.slots = classify_text(cell.text)


def _on_page(page_blocks: List[TemplateBlock], page_index: int) -> List[TemplateBlock]:
    """A vision backend reports every block on page 0 (it only sees one
    image); the caller knows which page that image was."""
    for block in page_blocks:
        block.page_index = page_index
    return page_blocks


def _use_vision_for_garbled_page(plumber_page, page_index: int, vision_backend_name: str) -> bool:
    """A text layer that exists but is garbage (broken font encoding, or a
    scan's OCR layer shredded into single letters -- see
    pdf_layout.text_layer_is_garbled) goes to the vision backend, like a
    scanned page. With no vision backend configured there's nothing better
    to fall back to, so the native (garbled) extraction is kept -- its
    positions/fonts are still right -- and a warning says what to do."""
    if not text_layer_is_garbled(plumber_page):
        return False
    if vision_backend_name == "none":
        print(
            f"WARNING: page {page_index}: the text layer looks garbled (broken font encoding or shredded OCR); "
            "extracting it anyway -- pass --vision-backend llm_vision to read this page from its image instead"
        )
        return False
    print(f"page {page_index}: garbled text layer, using the {vision_backend_name!r} vision backend")
    return True


# A photo/scan whose aspect ratio is within this of a known paper size is
# taken to be that paper (a phone photo or a trimmed scan is never exact).
_PAPER_ASPECT_TOLERANCE = 0.03
# ISO A3/A4/A5 share one aspect ratio, so an image alone can't tell them
# apart: the most common paper that fits wins.
_PAPER_PREFERENCE = ("A4", "Letter", "Legal", "A3")


def screenshot_dpi(image: Image.Image, default_dpi: int) -> int:
    """The resolution a page image was captured at, so its page comes out
    the real paper size: the file's own DPI when it records one, else the
    DPI that makes it the first paper in _PAPER_PREFERENCE whose aspect
    ratio it matches -- a 3437x2409px scan with no DPI is A4 landscape at
    ~294 dpi, not a 1237x867pt page at the default 200. An image that
    matches no paper keeps `default_dpi`."""
    recorded = image.info.get("dpi")
    if recorded and recorded[0] and recorded[0] > 1:
        return round(float(recorded[0]))
    long_px, short_px = max(image.size), min(image.size)
    for name in _PAPER_PREFERENCE:
        short_pt, long_pt = sorted(KNOWN_PAGE_SIZES_PT[name])
        if abs((long_px / short_px) / (long_pt / short_pt) - 1.0) <= _PAPER_ASPECT_TOLERANCE:
            return round(long_px * 72 / long_pt)
    return default_dpi


def extract_template(
    pdf_path: Optional[Path] = None,
    screenshots: Optional[List[Path]] = None,
    vision_backend_name: str = "none",
    dpi: int = 200,
    save_renders: bool = False,
    render_dir: Optional[Path] = None,
    max_refine_iterations: int = 1,
    refine_log_path: Optional[Path] = None,
) -> TemplateDocument:
    screenshots = screenshots or []
    backend = get_vision_backend(vision_backend_name)
    if hasattr(backend, "configure_refine"):
        backend.configure_refine(max_refine_iterations)
    # With the LLM selected the model builds every page's template: from the
    # text layer (words + boxes) when the page has a usable one, from the
    # page image otherwise. pdf_layout's own heuristics only run without a
    # model (vision backend "none").
    text_backend = LLMTextBackend() if vision_backend_name == "llm_vision" else None

    blocks: List[TemplateBlock] = []

    if pdf_path is not None:
        out_dir = render_dir if save_renders else None
        pages, page_images = render_pages(pdf_path, out_dir, dpi)

        with pdfplumber.open(str(pdf_path)) as pdf:
            for page_index, (plumber_page, image) in enumerate(zip(pdf.pages, page_images)):
                usable_text = has_text_layer(plumber_page) and not _use_vision_for_garbled_page(
                    plumber_page, page_index, vision_backend_name
                )
                model_margins: Dict[str, float] = {}
                if usable_text and text_backend is not None:
                    page_blocks, model_margins = text_backend.analyze_text_layer(plumber_page, page_index)
                elif usable_text:
                    page_blocks = extract_page_blocks(plumber_page, page_index)
                else:
                    page_blocks = _on_page(backend.analyze(image), page_index)
                blocks.extend(page_blocks)
                if page_index < len(pages):
                    compute_page_geometry(pages[page_index], page_blocks)
                    for key, value in model_margins.items():
                        setattr(pages[page_index], key, value)

        all_pages = list(pages)
    else:
        if not screenshots:
            raise ValueError("either pdf_path or at least one screenshot is required")
        all_pages = []

    for shot_path in screenshots:
        image = Image.open(shot_path)
        page_index = len(all_pages)
        shot_dpi = screenshot_dpi(image, dpi)
        width_pt = image.width * 72 / shot_dpi
        height_pt = image.height * 72 / shot_dpi
        new_page = TemplatePage(index=page_index, width_pt=width_pt, height_pt=height_pt, dpi=shot_dpi, render_path=str(shot_path))
        all_pages.append(new_page)
        page_blocks = _on_page(backend.analyze(image), page_index)
        blocks.extend(page_blocks)
        compute_page_geometry(new_page, page_blocks)

    for block in blocks:
        _classify_block_in_place(block)

    # `source_pdf` stays a string per schema.py's existing field even when
    # there's no real PDF -- the image-only path records its screenshot
    # paths there instead.
    source = str(pdf_path) if pdf_path is not None else f"screenshots:{','.join(str(p) for p in screenshots)}"

    if refine_log_path is not None and hasattr(backend, "refine_log"):
        refine_log_path.parent.mkdir(parents=True, exist_ok=True)
        text_log = text_backend.refine_log if text_backend is not None else []
        with open(refine_log_path, "w", encoding="utf-8") as f:
            json.dump(backend.refine_log + text_log, f, indent=2)

    return TemplateDocument(
        source_pdf=source,
        pages=all_pages,
        blocks=blocks,
        extracted_at=datetime.now(timezone.utc).isoformat(),
    )


def write_template(doc: TemplateDocument, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(doc.to_dict(), f, allow_unicode=True, sort_keys=False)
