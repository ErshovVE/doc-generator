"""docgen/samples/layout_metric.py: the scoring math on hand-built blocks,
plus a layout-fidelity regression suite -- real extract -> fill -> build ->
LibreOffice runs on small source PDFs built here, each held to a minimum
score. A change to extraction/fill/builder that makes the reproduction
drift (spacing, margins, page breaks, columns) fails here with the score
it dropped to, instead of only being visible by eyeballing side_by_side.png.

Thresholds sit a few hundredths under the scores last measured (table
0.981, two pages 0.997, two columns 0.995, built-in samples 0.989-0.997):
raise them when a fix lifts a score, never lower them to make a change
pass."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict

import pytest
from docx import Document

from docgen.convert import convert_docx_to_pdf
from docgen.extract.schema import TemplateBlock
from docgen.samples.layout_metric import apply_image_scores, compare_page_blocks, compare_to_baseline


def _block(x0: float, top: float, text: str = "text", type_: str = "paragraph") -> TemplateBlock:
    return TemplateBlock(type=type_, page_index=0, text=text, bbox=(x0, top, x0 + 100.0, top + 11.0))


def test_identical_layout_scores_one():
    page = [_block(90, 70), _block(90, 100), _block(90, 150, type_="table", text=None)]
    report = compare_page_blocks([page], [list(page)])
    assert report.score == pytest.approx(1.0)
    assert report.pages[0].mean_dx_pt == 0.0


def test_offset_lowers_the_score_proportionally_and_width_is_ignored():
    source = [_block(90, 70)]
    shifted = [TemplateBlock(type="paragraph", page_index=0, text="much longer fake text", bbox=(90, 88, 400, 99))]
    report = compare_page_blocks([source], [shifted])
    assert report.score == pytest.approx(0.5)  # 18pt of a 36pt radius; the different width doesn't count
    assert report.pages[0].mean_dy_pt == pytest.approx(18.0)


def test_missing_extra_and_wrong_kind_blocks_cost_score():
    source = [_block(90, 70), _block(90, 100)]
    assert compare_page_blocks([source], [[_block(90, 70)]]).score == pytest.approx(0.5)
    assert compare_page_blocks([source], [source + [_block(90, 130)]]).score == pytest.approx(2 / 3, abs=1e-3)
    as_table = [_block(90, 70), _block(90, 100, type_="table", text=None)]
    assert compare_page_blocks([source], [as_table]).score == pytest.approx(0.5)


def test_extra_generated_page_is_penalized_and_missing_page_scores_zero():
    page = [_block(90, 70)]
    assert compare_page_blocks([page], [page, page]).score == pytest.approx(0.5)
    assert compare_page_blocks([page, page], [page]).score == pytest.approx(0.5)


def test_image_scores_replace_unmeasurable_pages_and_rescore_the_document():
    # Page 0's source blocks are OCR junk (127 blocks nothing matches);
    # page 1 is a normal text page that matched perfectly.
    junk = [_block(10 + i, 10 + i) for i in range(127)]
    good = [_block(90, 70)]
    report = compare_page_blocks([junk, good], [[_block(300, 500)], list(good)])
    assert report.pages[0].score == pytest.approx(0.0)

    rescored = apply_image_scores(report, {0: (0.8, 90)})

    page0 = rescored.pages[0]
    assert (page0.score, page0.method, page0.source_rotation_deg) == (0.8, "image", 90)
    assert rescored.pages[1].method == "blocks"
    assert rescored.score == pytest.approx((0.8 + 1.0) / 2)
    assert "page images" in rescored.summary() and "90" in rescored.summary()
    # The input report is left as it was.
    assert report.pages[0].method == "blocks"


def test_compare_to_baseline_reports_only_drops_beyond_tolerance():
    baseline = {"a.pdf": 0.90, "b.pdf": 0.80, "c.pdf": 0.70}
    scores = {"a.pdf": 0.89, "b.pdf": 0.70, "new.pdf": 0.10}
    assert compare_to_baseline(scores, baseline, tolerance=0.02) == ["b.pdf: 0.800 -> 0.700"]


# ---------------------------------------------------------------------------
# regression suite (needs LibreOffice)
# ---------------------------------------------------------------------------

def _table_document(document) -> None:
    document.add_paragraph("Header paragraph text for the document body here.")
    table = document.add_table(rows=4, cols=3)
    table.style = "Table Grid"
    for r in range(4):
        for c in range(3):
            table.cell(r, c).text = f"cell {r}{c}"
    document.add_paragraph("Footer paragraph text after the table body here.")


def _two_page_document(document) -> None:
    document.add_paragraph("Page one heading text for the first page of the document.")
    for i in range(5):
        document.add_paragraph(f"First page line number {i} with some ordinary body text.")
    document.add_page_break()
    document.add_paragraph("Second page starts here with different content entirely.")
    for i in range(3):
        document.add_paragraph(f"Second page line {i}: ИНН 7707083893 от 12.05.2024.")


def _two_column_document(document) -> None:
    document.add_paragraph("ИЗВЕЩЕНИЕ ОБ ОПЛАТЕ")
    table = document.add_table(rows=1, cols=2)  # borderless: reads as two text columns
    left = ["Получатель: Иванова Мария Петровна", "г. Казань, ул. Баумана, д. 12, кв. 4",
            "Лицевой счет: 99439296", "Телефон: +7 900 123-45-67"]
    right = ["Расчетный период: 08.2024", "ИНН 7707083893", "Р/с 40817810900000012345",
             "Сумма к оплате: 1 234,56 руб."]
    for cell, lines in zip(table.rows[0].cells, (left, right)):
        cell.paragraphs[0].text = lines[0]
        for line in lines[1:]:
            cell.add_paragraph(line)
    document.add_paragraph("Итого начислено за период по всем услугам согласно тарифам поставщика.")


# Each case's source: a function that fills a python-docx Document, or the
# name of a docgen.samples built-in (letterhead image, borderless and
# rule-only tables, fill-in lines, wrapped paragraphs), rendered with seed 7.
_REGRESSION_CASES: Dict[str, tuple] = {
    "table": (_table_document, 0.96),
    "two_pages": (_two_page_document, 0.97),
    "two_columns": (_two_column_document, 0.97),
    "sample_letter": ("letter", 0.97),
    "sample_bank_statement": ("bank_statement", 0.97),
    "sample_receipt": ("receipt", 0.97),
    "sample_delivery_note": ("delivery_note", 0.97),
    "sample_contract": ("contract", 0.97),
    "sample_rental_agreement": ("rental_agreement", 0.97),
    "sample_service_act": ("service_act", 0.97),
}


def _build_source_docx(source, docx_path: Path) -> None:
    if isinstance(source, str):
        from docgen.samples.__main__ import _generate_one
        from docgen.samples.templates import DEFAULT_LOGO_DIR

        name = _generate_one(source, 0, 7, "ru_RU", [DEFAULT_LOGO_DIR], docx_path.parent).split(":")[0]
        (docx_path.parent / name).rename(docx_path)
        return
    document = Document()
    source(document)
    document.save(str(docx_path))


@pytest.mark.parametrize("name", sorted(_REGRESSION_CASES))
def test_layout_fidelity_regression(name: str, tmp_path: Path, soffice_path: str):
    from docgen.samples.compare_to_source import compare_fill_to_source

    source, min_score = _REGRESSION_CASES[name]
    docx_path = tmp_path / f"{name}.docx"
    _build_source_docx(source, docx_path)
    source_pdf = convert_docx_to_pdf(docx_path, tmp_path / "source", soffice_path)

    result = compare_fill_to_source(source_pdf, tmp_path / "out", renderer="libreoffice")
    report = json.loads(result["layout_metrics"].read_text(encoding="utf-8"))

    assert report["generated_pages"] == report["source_pages"], report
    assert report["score"] >= min_score, json.dumps(report, indent=2, ensure_ascii=False)


def test_right_flush_value_in_the_wrong_place_is_caught():
    # Same left edge, but the right-flush part ends 70pt too far right --
    # the old tab-stop bug; a left-edge-only comparison scored this 1.0.
    source = TemplateBlock(type="paragraph", page_index=0, text="JSC\tMoscow", bbox=(70, 100, 525, 111),
                           right_tab_stop_pt=525.0)
    generated = TemplateBlock(type="paragraph", page_index=0, text="JSC\tMoscow", bbox=(70, 100, 595, 111),
                              right_tab_stop_pt=595.0)
    assert compare_page_blocks([[source]], [[generated]]).score == 0.0
    ok = TemplateBlock(type="paragraph", page_index=0, text="JSC\tKazan", bbox=(70, 100, 524, 111))
    assert compare_page_blocks([[source]], [[ok]]).score > 0.95
