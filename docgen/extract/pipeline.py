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
from typing import List, Optional

import pdfplumber
import yaml
from PIL import Image

from .classify import classify_text
from .pdf_layout import compute_page_geometry, extract_page_blocks, has_text_layer, text_layer_is_garbled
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

    blocks: List[TemplateBlock] = []

    if pdf_path is not None:
        out_dir = render_dir if save_renders else None
        pages, page_images = render_pages(pdf_path, out_dir, dpi)

        with pdfplumber.open(str(pdf_path)) as pdf:
            for page_index, (plumber_page, image) in enumerate(zip(pdf.pages, page_images)):
                if has_text_layer(plumber_page) and not _use_vision_for_garbled_page(
                    plumber_page, page_index, vision_backend_name
                ):
                    page_blocks = extract_page_blocks(plumber_page, page_index)
                else:
                    page_blocks = backend.analyze(image)
                blocks.extend(page_blocks)
                if page_index < len(pages):
                    compute_page_geometry(pages[page_index], page_blocks)

        all_pages = list(pages)
    else:
        if not screenshots:
            raise ValueError("either pdf_path or at least one screenshot is required")
        all_pages = []

    for shot_path in screenshots:
        image = Image.open(shot_path)
        page_index = len(all_pages)
        width_pt = image.width * 72 / dpi
        height_pt = image.height * 72 / dpi
        new_page = TemplatePage(index=page_index, width_pt=width_pt, height_pt=height_pt, dpi=dpi, render_path=str(shot_path))
        all_pages.append(new_page)
        page_blocks = backend.analyze(image)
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
        with open(refine_log_path, "w", encoding="utf-8") as f:
            json.dump(backend.refine_log, f, indent=2)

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
