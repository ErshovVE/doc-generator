"""
Shared helpers for the docx -> PDF -> pdfminer "contract" tests.

These tests don't care *how* a PDF was produced (LibreOffice, Word/docx2pdf,
Aspose, LaTeX, ...). They only check that the resulting PDF still gives us
the three guarantees the whole ground-truth extraction strategy depends on:

  1. text survives as real (vector) text, not a rasterized image
  2. per-run text color survives conversion and doesn't bleed into
     neighbouring runs
  3. color-only differences between two otherwise-identical documents do
     not change pagination or glyph positions

Swap `find_soffice` / `convert_docx_to_pdf` for a different backend
(docx2pdf, Gotenberg, ...) and the same tests in test_docx_pdf_contract.py
should keep working unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from pdfminer.high_level import extract_pages
from pdfminer.layout import LTChar, LTContainer, LTCurve, LTTextLine

from docgen.convert import convert_docx_to_pdf, find_soffice  # noqa: F401 -- re-exported for the test files

RGB = tuple  # (int, int, int) -- kept loose to avoid py3.9 generic-alias issues


# --------------------------------------------------------------------------
# docx builders
# --------------------------------------------------------------------------

def make_plain_docx(path: Path, sentinels: list) -> None:
    doc = Document()
    for token in sentinels:
        doc.add_paragraph(token)
    doc.save(str(path))


def make_colored_words_docx(path: Path, words_colors: list, font_size_pt: int = 16) -> None:
    """words_colors: list of (word, (r, g, b)) -- each word becomes its own
    colored run, separated by plain (uncolored) spaces."""
    doc = Document()
    p = doc.add_paragraph()
    for i, (word, color) in enumerate(words_colors):
        if i > 0:
            p.add_run(" ")
        run = p.add_run(word)
        run.font.size = Pt(font_size_pt)
        run.font.color.rgb = RGBColor(*color)
    doc.save(str(path))


def set_cell_shading(cell, rgb_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), rgb_hex)
    tc_pr.append(shd)


def make_shaded_table_docx(path: Path, shade_rgb) -> None:
    doc = Document()
    table = doc.add_table(rows=1, cols=1)
    cell = table.cell(0, 0)
    cell.text = "shaded"
    set_cell_shading(cell, "%02X%02X%02X" % tuple(shade_rgb))
    doc.save(str(path))


# --------------------------------------------------------------------------
# pdfminer extraction helpers
# --------------------------------------------------------------------------

def normalize_rgb(ncolor):
    """pdfminer color values are floats in [0, 1] (gray, RGB, or CMYK
    tuples). Normalize to an (r, g, b) 0-255 tuple, or None if unknown."""
    if ncolor is None:
        return None
    if isinstance(ncolor, (int, float)):
        v = round(ncolor * 255)
        return (v, v, v)
    if isinstance(ncolor, (tuple, list)):
        if len(ncolor) == 3:
            return tuple(round(c * 255) for c in ncolor)
        if len(ncolor) == 4:
            c, m, y, k = ncolor
            r = 255 * (1 - c) * (1 - k)
            g = 255 * (1 - m) * (1 - k)
            b = 255 * (1 - y) * (1 - k)
            return (round(r), round(g), round(b))
    return None


def colors_close(a, b, tol: int = 6) -> bool:
    if a is None:
        return False
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _iter_text_lines(element):
    if isinstance(element, LTTextLine):
        yield element
    elif isinstance(element, LTContainer):
        for child in element:
            yield from _iter_text_lines(child)


@dataclass
class WordSpan:
    text: str
    bbox: tuple
    colors: list = field(default_factory=list)


def extract_words(pdf_path: Path) -> list:
    """Group LTChars into whitespace-delimited words, each carrying its
    per-character bbox union and per-character fill color.

    Assumes test documents use distinct, non-repeating words -- this is a
    contract-test helper, not a general-purpose word extractor.
    """
    spans: list = []
    chars: list = []
    colors: list = []
    boxes: list = []

    def flush() -> None:
        if chars:
            x0 = min(b[0] for b in boxes)
            y0 = min(b[1] for b in boxes)
            x1 = max(b[2] for b in boxes)
            y1 = max(b[3] for b in boxes)
            spans.append(WordSpan("".join(chars), (x0, y0, x1, y1), list(colors)))
        chars.clear()
        colors.clear()
        boxes.clear()

    for page_layout in extract_pages(str(pdf_path)):
        for line in _iter_text_lines(page_layout):
            for obj in line:
                if isinstance(obj, LTChar) and obj.get_text().strip():
                    chars.append(obj.get_text())
                    colors.append(normalize_rgb(obj.graphicstate.ncolor))
                    boxes.append(obj.bbox)
                else:
                    flush()
            flush()
    flush()
    return spans


def iter_rects(pdf_path: Path):
    """Yield every filled/stroked vector shape (LTCurve/LTRect) on every
    page -- table cell shading shows up here, if it survives conversion
    as a vector object at all."""

    def walk(element):
        if isinstance(element, LTCurve):
            yield element
        if isinstance(element, LTContainer):
            for child in element:
                yield from walk(child)

    for page_layout in extract_pages(str(pdf_path)):
        yield from walk(page_layout)
