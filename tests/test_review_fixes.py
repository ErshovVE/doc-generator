"""Regression tests for the fixes from the 2026-09-22 repository review
(.claude/reviews/repo-review-2026-09-22.md) that didn't fit an existing
test module's topic."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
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
    assert _document_date(StyleSampler(RandomStyleConfig(), seed=None)) == date.today()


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
    in_ten_s = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10), usegmt=True)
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
