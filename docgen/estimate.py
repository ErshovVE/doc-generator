"""
Heuristic page-count estimation from content blocks.

This is a rough guess used to decide "keep adding content" while
assembling a document -- it is NOT a substitute for actually converting to
PDF and counting pages. For a real page count, use
tests/_pdf_contract_utils.py::convert_docx_to_pdf plus pdfminer's
extract_pages() once LibreOffice is available on the machine.

The constants below assume body text at ~9-13pt with 1.0-1.5 line
spacing on A4/Letter with the default margin range in docgen/style.py --
change them if your RandomStyleConfig departs a lot from those defaults.
"""
from __future__ import annotations

from typing import List

from .content.base import ContentBlock

WORDS_PER_PAGE = 500
TABLE_ROWS_PER_PAGE = 25
IMAGE_PAGE_FRACTION = 0.15
HEADING_PAGE_FRACTION = 0.05


def estimate_pages(blocks: List[ContentBlock]) -> float:
    words = 0
    table_rows = 0
    n_images = 0
    n_headings = 0

    for block in blocks:
        if block.type == "paragraph" and block.text:
            words += len(block.text.split())
        elif block.type == "heading":
            n_headings += 1
            if block.text:
                words += len(block.text.split())
        elif block.type == "table" and block.table:
            table_rows += len(block.table.rows)
        elif block.type == "image":
            n_images += 1

    return (
        words / WORDS_PER_PAGE
        + table_rows / TABLE_ROWS_PER_PAGE
        + n_images * IMAGE_PAGE_FRACTION
        + n_headings * HEADING_PAGE_FRACTION
    )
