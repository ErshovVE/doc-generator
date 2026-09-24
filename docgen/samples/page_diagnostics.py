"""
Plain-text reasons behind a low layout score, printed by compare_to_source
next to the score itself -- so whoever reads the run (a person, or an agent
running the compare-fill skill without reading the code) gets told WHY a
page scored low, not just that it did.

The layout score (layout_metric.py) says how far generated blocks sit from
the source's, but a near-zero page looks the same whether the source page
was a scan with an unusable text layer, the generated page came out empty,
or everything is shifted by one margin. This module names which of those
it is, from two inputs compare_to_source already has: what kind of page
each source page is (classify_source_page) and the per-page LayoutReport.

    hints = diagnose(classify_source_pages(pdf_path), layout_report, "none")

Every hint starts with "page N:" or "document:" and is ordered most
important first (page count, then unreadable source pages, then empty or
overfull pages, then systematic offsets) -- the same priority order the
compare-fill skill asks for.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional

import pdfplumber

from ..extract.pdf_layout import has_text_layer, text_layer_is_garbled
from .layout_metric import LayoutReport, PageReport

# An image covering at least this share of the page makes it a scan.
_FULL_PAGE_IMAGE_AREA_RATIO = 0.8
# A generated page with at most this many blocks, against a source page with
# at least _EMPTY_PAGE_MIN_SOURCE_BLOCKS, counts as (nearly) empty.
_EMPTY_PAGE_MAX_BLOCKS = 1
_EMPTY_PAGE_MIN_SOURCE_BLOCKS = 5
# Generated blocks beyond this multiple of the source's (and at least
# _OVERFULL_MIN_EXTRA more) mean content landed on the wrong page or split.
_OVERFULL_RATIO = 2.0
_OVERFULL_MIN_EXTRA = 10
# Mean offset of matched blocks (pt) worth calling systematic, and the
# minimum matched pairs for that mean to mean anything.
_SYSTEMATIC_OFFSET_PT = 6.0
_SYSTEMATIC_OFFSET_MIN_MATCHED = 3
# Pages below this score get a pointer to their per-page images.
_LOW_PAGE_SCORE = 0.5


@dataclass(frozen=True)
class SourcePage:
    page_index: int
    # "text" | "scan_with_text_layer" | "image_only" | "unreadable_text_layer"
    kind: str


def _has_full_page_image(page: Any) -> bool:
    page_area = float(page.width) * float(page.height)
    return any(
        (image["x1"] - image["x0"]) * (image["bottom"] - image["top"]) >= _FULL_PAGE_IMAGE_AREA_RATIO * page_area
        for image in page.images
    )


def classify_source_page(page: Any, page_index: int) -> SourcePage:
    """What kind of page a pdfplumber page is, as far as extraction goes:
    native text, a scan with a usable OCR layer, a scan with no text layer,
    or a text layer extraction can't use (text_layer_is_garbled)."""
    if not has_text_layer(page):
        return SourcePage(page_index, "image_only")
    if text_layer_is_garbled(page):
        return SourcePage(page_index, "unreadable_text_layer")
    if _has_full_page_image(page):
        return SourcePage(page_index, "scan_with_text_layer")
    return SourcePage(page_index, "text")


def classify_source_pages(pdf_path: Path) -> List[SourcePage]:
    with pdfplumber.open(str(pdf_path)) as pdf:
        return [classify_source_page(page, index) for index, page in enumerate(pdf.pages)]


# vision_backend value meaning "built from an existing template": how its
# blocks were extracted is unknown, so re-extraction advice is conditional.
FROM_TEMPLATE = "template"


def _source_page_hint(page: SourcePage, vision_backend: str) -> Optional[str]:
    n = page.page_index
    if page.kind in ("unreadable_text_layer", "image_only") and vision_backend == FROM_TEMPLATE:
        what = "text layer is unreadable" if page.kind == "unreadable_text_layer" else "is a scan with no text layer"
        return f"page {n}: the source {what}, so its layout score is measured from the page images"
    if page.kind == "unreadable_text_layer":
        if vision_backend == "none":
            return (
                f"page {n}: the source text layer is unreadable (broken encoding or OCR shredded into single "
                "letters), so this page was extracted as junk -- re-run with --vision-backend llm_vision to "
                "read it from the page image (its layout score is measured from the page images)"
            )
        return (
            f"page {n}: the source text layer is unreadable, so this page was read by the {vision_backend!r} "
            "vision backend; its layout score is measured from the page images"
        )
    if page.kind == "image_only":
        if vision_backend == "none":
            return (
                f"page {n}: the source is a scan with no text layer, so nothing was extracted from it -- "
                "re-run with --vision-backend llm_vision"
            )
        return (
            f"page {n}: the source is a scan with no text layer, read by the {vision_backend!r} vision "
            "backend; its layout score is measured from the page images"
        )
    if page.kind == "scan_with_text_layer":
        return (
            f"page {n}: the source is a scanned page with an OCR text layer -- text and positions come from "
            "that OCR, so expect OCR typos and a scan's skew/offset, not a builder bug"
        )
    return None


def _image_page_hints(page: PageReport) -> List[str]:
    """Hints for a page scored from images (layout_metric method="image"):
    its source "blocks" are junk or absent, so block counts say nothing."""
    n = page.page_index
    hints: List[str] = []
    if page.source_rotation_deg:
        hints.append(
            f"page {n}: the source is a landscape page scanned sideways (its text runs vertically) -- it was "
            f"turned upright for scoring; if the generated page is portrait, set orientation: landscape on "
            f"pages[{n}] in the template (each page's orientation is honored: a page that differs from the "
            "one before it gets its own section)"
        )
    if page.score < _LOW_PAGE_SCORE:
        hints.append(
            f"page {n}: low layout score {page.score:.2f} measured from the page images -- compare "
            f"pages/side_by_side_page_{n:03d}.png and diff_page_{n:03d}.png"
        )
    return hints


def _layout_page_hints(page: PageReport) -> List[str]:
    n = page.page_index
    if page.method == "image":
        return _image_page_hints(page)
    hints: List[str] = []
    if page.generated_blocks <= _EMPTY_PAGE_MAX_BLOCKS and page.source_blocks >= _EMPTY_PAGE_MIN_SOURCE_BLOCKS:
        hints.append(
            f"page {n}: the generated page is (nearly) empty -- {page.generated_blocks} block(s) vs "
            f"{page.source_blocks} in the source; its content was dropped or pushed onto later pages"
        )
    elif (
        page.generated_blocks > _OVERFULL_RATIO * page.source_blocks
        and page.generated_blocks - page.source_blocks >= _OVERFULL_MIN_EXTRA
    ):
        hints.append(
            f"page {n}: the generated page has {page.generated_blocks} blocks vs {page.source_blocks} in the "
            "source -- content from another page landed here, or lines were split/wrapped"
        )
    if page.matched >= _SYSTEMATIC_OFFSET_MIN_MATCHED and page.mean_dx_pt is not None:
        shifts = []
        if abs(page.mean_dx_pt) >= _SYSTEMATIC_OFFSET_PT:
            shifts.append(f"{abs(page.mean_dx_pt):.0f}pt to the {'right' if page.mean_dx_pt > 0 else 'left'}")
        if page.mean_dy_pt is not None and abs(page.mean_dy_pt) >= _SYSTEMATIC_OFFSET_PT:
            shifts.append(f"{abs(page.mean_dy_pt):.0f}pt {'down' if page.mean_dy_pt > 0 else 'up'}")
        if shifts:
            hints.append(
                f"page {n}: matched blocks are shifted {' and '.join(shifts)} on average -- a systematic "
                "margin/indent offset rather than individual misplaced blocks"
            )
    if page.score < _LOW_PAGE_SCORE and not hints:
        hints.append(
            f"page {n}: low layout score {page.score:.2f} ({page.matched} of {page.source_blocks} source blocks "
            f"matched) -- compare pages/side_by_side_page_{n:03d}.png and diff_page_{n:03d}.png"
        )
    return hints


def diagnose(
    source_pages: List[SourcePage], report: Optional[LayoutReport], vision_backend: str
) -> List[str]:
    """Hints explaining a run's layout score, most important first; empty
    for a clean run. `report` is None when no layout metric was computed
    (mammoth renderer) -- then only the source-page hints apply.
    `vision_backend` is the backend the template was extracted with, or
    FROM_TEMPLATE when the run was built from an existing template."""
    hints: List[str] = []
    if report is not None and report.generated_pages != report.source_pages:
        hints.append(
            f"document: the source has {report.source_pages} page(s) but the generated document has "
            f"{report.generated_pages} -- fix this first: every later page is compared against the wrong one"
        )
    hints.extend(h for h in (_source_page_hint(page, vision_backend) for page in source_pages) if h)
    if report is not None:
        for page in report.pages:
            hints.extend(_layout_page_hints(page))
    return hints
