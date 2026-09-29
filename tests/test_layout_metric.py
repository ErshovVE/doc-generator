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
from docgen.samples.layout_metric import (
    apply_image_scores,
    compare_page_words,
    compare_to_baseline,
    measure_image_layout_fidelity,
)


def _text_band_page(band_top: int):
    from PIL import Image

    page = Image.new("RGB", (595, 842), "white")
    page.paste((0, 0, 0), (60, band_top, 530, band_top + 14))
    return page


def test_image_source_is_scored_from_page_images(tmp_path: Path):
    # A photo/scan file has no PDF to re-extract blocks from: every page is
    # compared by where the ink is, and a missing generated page scores 0.
    generated_pdf = tmp_path / "filled.pdf"
    _text_band_page(100).save(str(generated_pdf), "PDF", resolution=72)

    report = measure_image_layout_fidelity([_text_band_page(100), _text_band_page(400)], generated_pdf)

    assert (report.source_pages, report.generated_pages) == (2, 1)
    assert [page.method for page in report.pages] == ["image", "image"]
    assert report.pages[0].score == pytest.approx(1.0)
    assert report.pages[1].score == 0.0
    assert report.score == pytest.approx(0.5)


def _word(text: str, x0: float, top: float) -> dict:
    return {"text": text, "x0": x0, "top": top, "x1": x0 + 30.0, "bottom": top + 11.0}


def test_identical_words_score_one():
    page = [_word("Заявление", 90, 70), _word("от", 90, 100), _word("телефон", 200, 100)]
    report = compare_page_words([page], [list(page)])
    assert report.score == pytest.approx(1.0)
    assert report.pages[0].mean_dx_pt == 0.0


def test_moved_word_scores_by_distance_and_other_text_never_matches():
    report = compare_page_words([[_word("от", 90, 70)]], [[_word("от", 90, 88)]])
    assert report.score == pytest.approx(0.5)  # 18pt of a 36pt radius
    assert report.pages[0].mean_dy_pt == pytest.approx(18.0)
    assert compare_page_words([[_word("от", 90, 70)]], [[_word("до", 90, 70)]]).score == 0.0


def test_a_wrapped_line_costs_only_where_the_layout_breaks():
    # Everything from "б" down sits 15pt lower (one extra line above it):
    # only "б" is off relative to the word before it, "в" follows it fine.
    source = [_word("а", 90, 70), _word("б", 90, 100), _word("в", 90, 130)]
    generated = [_word("а", 90, 70), _word("б", 90, 115), _word("в", 90, 145)]
    report = compare_page_words([source], [generated])
    assert report.score == pytest.approx((1 + (1 - 15 / 36) + 1) / 3, abs=1e-3)
    assert report.pages[0].mean_dy_pt == pytest.approx(10.0)  # absolute drift still reported


def test_missing_extra_words_and_pages_cost_score():
    source = [_word("а", 90, 70), _word("б", 90, 100)]
    assert compare_page_words([source], [source[:1]]).score == pytest.approx(0.5)
    assert compare_page_words([source], [source + [_word("в", 90, 130)]]).score == pytest.approx(2 / 3, abs=1e-3)
    assert compare_page_words([source], [source, source]).score == pytest.approx(0.5)


def test_image_scores_replace_unmeasurable_pages_and_rescore_the_document():
    good = [_word("а", 90, 70)]
    report = compare_page_words([[_word("junk", 10, 10)], good], [[], list(good)])
    rescored = apply_image_scores(report, {0: (0.8, 90)})
    assert (rescored.pages[0].score, rescored.pages[0].method, rescored.pages[0].source_rotation_deg) == (0.8, "image", 90)
    assert rescored.pages[1].method == "words"
    assert rescored.score == pytest.approx((0.8 + 1.0) / 2)
    assert report.pages[0].method == "words"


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
