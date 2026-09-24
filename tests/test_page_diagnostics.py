from __future__ import annotations

from types import SimpleNamespace
from typing import List, Optional

from docgen.samples.layout_metric import LayoutReport, PageReport
from docgen.samples.page_diagnostics import FROM_TEMPLATE, SourcePage, classify_source_page, diagnose

_PAGE_W, _PAGE_H = 595.0, 842.0
_FULL_PAGE_IMAGE = {"x0": 0.0, "top": 0.0, "x1": _PAGE_W, "bottom": _PAGE_H}
_REAL_TEXT = "Акт приема-передачи первичных документов по договору поставки от 06 августа " * 3
_SHREDDED_OCR = "о т э Ф т Ф Ф Ф Ф о ь х Ё о хз о х т Ё х ь д с Ф Ф Ф о б з Б Б с Е о х о о " * 3


def _page(text: str, images: Optional[list] = None) -> SimpleNamespace:
    return SimpleNamespace(extract_text=lambda: text, images=images or [], width=_PAGE_W, height=_PAGE_H)


def _page_report(index: int, source: int, generated: int, matched: int, score: float,
                 dx: Optional[float] = None, dy: Optional[float] = None) -> PageReport:
    return PageReport(index, source, generated, matched, score, dx, dy)


def _report(source_pages: int, generated_pages: int, pages: List[PageReport]) -> LayoutReport:
    return LayoutReport(source_pages, generated_pages, 0.5, pages)


def _hints_for(hints: List[str], page_index: int) -> str:
    return " ".join(h for h in hints if h.startswith(f"page {page_index}:"))


def test_classify_source_page_kinds():
    assert classify_source_page(_page(_REAL_TEXT), 0).kind == "text"
    assert classify_source_page(_page(_REAL_TEXT, [_FULL_PAGE_IMAGE]), 0).kind == "scan_with_text_layer"
    assert classify_source_page(_page("", [_FULL_PAGE_IMAGE]), 0).kind == "image_only"
    assert classify_source_page(_page(_SHREDDED_OCR, [_FULL_PAGE_IMAGE]), 0).kind == "unreadable_text_layer"


def test_diagnose_reports_page_count_mismatch_first():
    pages = [SourcePage(0, "text"), SourcePage(1, "text")]
    report = _report(2, 5, [_page_report(0, 20, 20, 20, 0.9), _page_report(1, 20, 20, 20, 0.9)])

    hints = diagnose(pages, report, vision_backend="none")

    assert hints[0].startswith("document:") and "2" in hints[0] and "5" in hints[0]


def test_diagnose_names_unreadable_text_layer_and_the_fix():
    pages = [SourcePage(0, "unreadable_text_layer")]

    hints = diagnose(pages, _report(1, 1, [_page_report(0, 127, 1, 1, 0.006)]), vision_backend="none")

    page_hints = _hints_for(hints, 0)
    assert "unreadable" in page_hints
    assert "--vision-backend llm_vision" in page_hints
    assert "page images" in page_hints


def test_diagnose_image_scored_page_reports_rotation_and_skips_block_counts():
    image_page = PageReport(0, 127, 19, 0, 0.68, None, None, method="image", source_rotation_deg=90)

    hints = diagnose([SourcePage(0, "unreadable_text_layer")], _report(1, 1, [image_page]), "llm_vision")
    page_hints = _hints_for(hints, 0)

    assert "sideways" in page_hints and "orientation: landscape" in page_hints
    # 127 junk "source blocks" vs 19 generated must not read as a content gap.
    assert "127" not in page_hints and "empty" not in page_hints


def test_diagnose_from_a_template_gives_no_re_extraction_advice():
    # Built from an (edited) template, only YAML-level advice applies --
    # "re-extract" there led an agent to discard its own edits.
    page_hints = _hints_for(diagnose([SourcePage(0, "unreadable_text_layer")], None, FROM_TEMPLATE), 0)

    assert "page images" in page_hints
    assert "vision-backend" not in page_hints and "extract" not in page_hints.replace("extracted", "")


def test_diagnose_flags_empty_generated_page_and_overfull_one():
    pages = [SourcePage(0, "text"), SourcePage(1, "text")]
    report = _report(2, 2, [_page_report(0, 127, 1, 1, 0.006), _page_report(1, 11, 81, 1, 0.0)])

    hints = diagnose(pages, report, vision_backend="none")

    assert "empty" in _hints_for(hints, 0)
    assert "81" in _hints_for(hints, 1) and "11" in _hints_for(hints, 1)


def test_diagnose_reports_systematic_offset_of_matched_blocks():
    pages = [SourcePage(0, "text")]
    report = _report(1, 1, [_page_report(0, 30, 30, 28, 0.6, dx=+18.0, dy=-0.5)])

    page_hints = _hints_for(diagnose(pages, report, vision_backend="none"), 0)

    assert "right" in page_hints and "18" in page_hints


def test_diagnose_is_quiet_for_a_good_page():
    pages = [SourcePage(0, "text")]
    report = _report(1, 1, [_page_report(0, 30, 31, 30, 0.97, dx=0.4, dy=-0.2)])

    assert diagnose(pages, report, vision_backend="none") == []


def test_diagnose_warns_about_scans_even_without_a_report():
    hints = diagnose([SourcePage(0, "image_only"), SourcePage(1, "scan_with_text_layer")], None, vision_backend="none")

    assert "no text layer" in _hints_for(hints, 0)
    assert "OCR" in _hints_for(hints, 1)
