"""Regression tests for repository review fixes that didn't fit an existing
test module's topic."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import pytest
from PIL import Image, ImageStat

from docgen.builder import _document_date, _layout_table_grid, build_docx
from docgen.content import wikipedia
from docgen.content.base import ContentBlock, TableCellContent, TableContent
from docgen.content.local_images import list_local_images
from docgen.convert import convert_docx_to_pdf
from docgen.samples.pixel_diff import build_diff_png
from docgen.style import RandomStyleConfig, StyleSampler


def test_document_date_is_stable_for_a_seed_and_does_not_consume_sampler_rng():
    sampler = StyleSampler(RandomStyleConfig(), seed=7)
    state_before = sampler.rng.getstate()
    first = _document_date(sampler)
    assert sampler.rng.getstate() == state_before
    assert first == _document_date(StyleSampler(RandomStyleConfig(), seed=7))
    assert date(2015, 1, 1) <= first < date(2026, 1, 1)


def test_document_date_without_seed_is_today():
    assert _document_date(StyleSampler(RandomStyleConfig(), seed=None)) == datetime.now(tz=UTC).date()


def test_row_span_past_the_last_row_is_clamped():
    table = TableContent(rows=[
        [TableCellContent(text="a", row_span=5), TableCellContent(text="b")],
        [TableCellContent(text="c")],
    ])
    n_rows, _n_cols, placements = _layout_table_grid(table)
    assert n_rows == 2
    assert placements[0][2] == 2  # clamped from 5
    # and it actually renders instead of raising IndexError on merge()
    build_docx([ContentBlock(type="table", table=table)], StyleSampler(RandomStyleConfig(), seed=1))


def test_list_local_images_is_sorted(tmp_path: Path):
    for name in ("c.png", "a.png", "b.png"):
        Image.new("RGB", (4, 4)).save(tmp_path / name)
    paths = list_local_images([str(tmp_path)])
    assert paths == sorted(paths)


def test_retry_after_accepts_http_date_and_is_capped():
    in_ten_s = format_datetime(datetime.now(UTC) + timedelta(seconds=10), usegmt=True)
    assert 0 < wikipedia._retry_after_seconds(in_ten_s, fallback=1.0) <= 11
    assert wikipedia._retry_after_seconds("3600", fallback=1.0) == wikipedia._MAX_RETRY_AFTER_S
    assert wikipedia._retry_after_seconds("garbage", fallback=1.5) == 1.5
    assert wikipedia._retry_after_seconds(None, fallback=2.0) == 2.0


def test_article_title_is_percent_encoded(monkeypatch):
    seen = []
    monkeypatch.setattr(wikipedia, "_get_with_retry", lambda url: seen.append(url) or type("R", (), {"text": ""})())
    wikipedia._fetch_article_html("en", "AC/DC")
    assert seen[0].endswith("/html/AC%2FDC")


def test_diff_keeps_aspect_ratio_for_a_taller_multi_page_render(tmp_path: Path):
    # Left: one page, dark band in the top half. Right: the same page
    # followed by a blank second page (twice as tall). With the old
    # stretch-to-fit, the band landed in the wrong place and the whole
    # top half lit up as a difference; aspect-preserving fit lines it up.
    left = Image.new("RGB", (100, 200), "white")
    left.paste((0, 0, 0), (0, 20, 100, 60))
    right = Image.new("RGB", (100, 400), "white")
    right.paste((0, 0, 0), (0, 20, 100, 60))
    left.save(tmp_path / "l.png")
    right.save(tmp_path / "r.png")
    build_diff_png(tmp_path / "l.png", tmp_path / "r.png", tmp_path / "d.png")
    with Image.open(tmp_path / "d.png") as diff:
        red, green, _ = ImageStat.Stat(diff.convert("RGB")).mean
    assert red - green < 1.0


def test_convert_leaves_no_profile_dir_in_out_dir(tmp_path: Path, soffice_path: str):
    from docx import Document

    docx_path = tmp_path / "in.docx"
    document = Document()
    document.add_paragraph("hello")
    document.save(str(docx_path))
    out_dir = tmp_path / "out"
    convert_docx_to_pdf(docx_path, out_dir, soffice_path)
    assert sorted(p.name for p in out_dir.iterdir()) == ["in.pdf"]


def test_convert_cleanup_spares_other_documents_locks(tmp_path: Path, monkeypatch):
    # Параллельные конверсии делят один out dir (--parallel): зачистка .~lock.*
    # трогает только локи текущего документа, чужой живой лок соседнего потока
    # переживает вызов; unlink открытого файла на Windows (OSError) не роняет прогон.
    from docgen import convert

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / ".~lock.in.pdf#").write_text("stale junk of THIS document")
    (out_dir / ".~lock.other.pdf#").write_text("live sibling lock")

    def fake_run(docx_path, out_dir_, soffice_path, profile_dir, timeout):
        assert not (out_dir_ / ".~lock.in.pdf#").exists(), "own stale lock must be cleaned"
        assert (out_dir_ / ".~lock.other.pdf#").exists(), "another document's lock must survive"
        return out_dir_ / (docx_path.stem + ".pdf")

    monkeypatch.setattr(convert, "_run_soffice_convert", fake_run)
    pdf = convert.convert_docx_to_pdf(tmp_path / "in.docx", out_dir, "soffice")
    assert pdf.name == "in.pdf"
    assert (out_dir / ".~lock.other.pdf#").exists()


def test_source_page_change_starts_a_new_docx_page():
    from docx.oxml.ns import qn

    blocks = [
        ContentBlock(type="paragraph", text="page one", page_index=0),
        ContentBlock(type="paragraph", text="", page_index=1),  # renders nothing
        ContentBlock(type="paragraph", text="page two", page_index=1),
        ContentBlock(type="table", page_index=2, table=TableContent(rows=[[TableCellContent(text="t")]])),
        ContentBlock(type="paragraph", text="no page info"),  # generate.py-style block
    ]
    doc = build_docx(blocks, StyleSampler(RandomStyleConfig(), seed=3))
    body = [c for c in doc.element.body if c.tag != qn("w:sectPr")]

    def breaks_before(element) -> bool:
        return element.find(f"{qn('w:pPr')}/{qn('w:pageBreakBefore')}") is not None

    texts = [(el.tag.split("}")[1], "".join(t.text or "" for t in el.iter(qn("w:t"))), el) for el in body]
    page_two = next(el for tag, text, el in texts if text == "page two")
    assert breaks_before(page_two)
    page_one = next(el for tag, text, el in texts if text == "page one")
    assert not breaks_before(page_one)
    # the table gets a marker paragraph with the break right before it
    table_pos = next(i for i, (tag, _t, _el) in enumerate(texts) if tag == "tbl")
    assert breaks_before(body[table_pos - 1])


def test_extracted_table_row_heights_become_minimum_heights_without_vertical_padding():
    from docx.enum.table import WD_ROW_HEIGHT_RULE
    from docx.oxml.ns import qn
    from docx.shared import Pt

    table = TableContent(rows=[[TableCellContent(text="a")], [TableCellContent(text="b")]], row_heights_pt=[13.3, 20.0])
    doc = build_docx([ContentBlock(type="table", table=table)], StyleSampler(RandomStyleConfig(), seed=1))
    docx_table = doc.tables[0]
    assert [row.height for row in docx_table.rows] == [Pt(13.3), Pt(20.0)]
    assert all(row.height_rule == WD_ROW_HEIGHT_RULE.AT_LEAST for row in docx_table.rows)
    top_margin = docx_table.cell(0, 0)._tc.tcPr.find(qn("w:tcMar")).find(qn("w:top"))
    assert top_margin.get(qn("w:w")) == "0"


def test_ruled_extracted_table_rows_give_back_the_rule_width():
    # The measured heights run rule center to rule center; LibreOffice adds
    # the rule width on top of each row's trHeight, so it comes off here.
    from docx.shared import Pt

    rows = [[TableCellContent(text="a")], [TableCellContent(text="b")]]
    ruled = TableContent(rows=rows, row_heights_pt=[21.2, 35.7], border_style="full", border_width_pt=1.0)
    doc = build_docx([ContentBlock(type="table", table=ruled)], StyleSampler(RandomStyleConfig(), seed=1))
    assert [row.height for row in doc.tables[0].rows] == [Pt(20.2), Pt(34.7)]

    borderless = TableContent(rows=rows, row_heights_pt=[21.2, 35.7], border_style="none", border_width_pt=1.0)
    doc = build_docx([ContentBlock(type="table", table=borderless)], StyleSampler(RandomStyleConfig(), seed=1))
    assert [row.height for row in doc.tables[0].rows] == [Pt(21.2), Pt(35.7)]


def test_column_group_uses_extracted_column_starts_for_widths():
    from docx.oxml.ns import qn

    from docgen.style import fill_style_config

    blocks = [
        ContentBlock(type="paragraph", text="left", column=0, column_x0_pt=56.7, page_index=0),
        ContentBlock(type="paragraph", text="right", column=1, column_x0_pt=300.0, page_index=0),
    ]
    sampler = StyleSampler(fill_style_config(margins_cm=(2.0, 2.0, 2.0, 2.0)), seed=1)
    doc = build_docx(blocks, sampler)
    section = doc.sections[0]
    widths = [cell.width.pt for cell in doc.tables[0].rows[0].cells]
    text_width = section.page_width.pt - section.left_margin.pt - section.right_margin.pt
    assert widths[0] == pytest.approx(300.0 - section.left_margin.pt, abs=0.5)
    assert sum(widths) == pytest.approx(text_width, abs=0.5)
    assert doc.tables[0]._tbl.tblPr.find(qn("w:tblInd")).get(qn("w:w")) == "0"


def test_tab_stops_are_placed_relative_to_the_text_area():
    from docgen.style import fill_style_config

    block = ContentBlock(type="paragraph", text="Пол:\t\u2610 М", tab_stops_pt=[220.0], page_index=0)
    doc = build_docx([block], StyleSampler(fill_style_config(margins_cm=(2.0, 2.0, 2.0, 2.0)), seed=1))
    stops = doc.paragraphs[0].paragraph_format.tab_stops
    assert len(stops) == 1
    assert stops[0].position.pt == pytest.approx(220.0 - doc.sections[0].left_margin.pt, abs=0.1)


@pytest.mark.parametrize("header_bold, expected", [(False, False), (True, True), (None, True)])
def test_extracted_header_weight_overrides_the_config(header_bold, expected):
    from docgen.style import fill_style_config  # header_row_bold=True

    table = TableContent(rows=[[TableCellContent(text="H", is_header=True)], [TableCellContent(text="b")]],
                         header_bold=header_bold)
    doc = build_docx([ContentBlock(type="table", table=table)], StyleSampler(fill_style_config(), seed=1))
    assert bool(doc.tables[0].cell(0, 0).paragraphs[0].runs[0].font.bold) is expected


def test_standalone_rule_renders_as_a_one_point_bordered_paragraph():
    from docx.oxml.ns import qn

    from docgen.style import fill_style_config

    block = ContentBlock(type="paragraph", text="", trailing_blank_width_pt=200.0, left_indent_pt=-3.0,
                         space_before_pt=5.0, page_index=0)
    doc = build_docx([block], StyleSampler(fill_style_config(), seed=1))
    paragraph = doc.paragraphs[0]
    assert paragraph.text == ""  # no "_" glyphs
    assert paragraph.paragraph_format.line_spacing.pt == pytest.approx(1.0)
    borders = paragraph._p.pPr.find(qn("w:pBdr"))
    assert borders.find(qn("w:bottom")) is not None and borders.find(qn("w:top")) is None


def test_image_without_bytes_gets_a_placeholder_of_the_source_size():
    from docgen.content.base import ImageContent
    from docgen.style import fill_style_config

    block = ContentBlock(type="image", image=ImageContent(source_url="", alt_text=""), image_size_pt=(226.8, 70.9),
                         alignment="center", space_before_pt=0.0, page_index=0)
    doc = build_docx([block], StyleSampler(fill_style_config(), seed=1))
    shapes = doc.inline_shapes
    assert len(shapes) == 1
    assert shapes[0].width.pt == pytest.approx(226.8, abs=0.1)
    assert shapes[0].height.pt == pytest.approx(70.9, abs=0.1)
