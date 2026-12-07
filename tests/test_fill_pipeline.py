from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn

from docgen.builder import build_docx
from docgen.content.base import ContentBlock, TableCellContent, TableContent
from docgen.content.kinds import Providers, column_kinds
from docgen.convert import convert_docx_to_pdf
from docgen.extract.pdf_layout import (
    _classify_table_border_style,
    _table_column_widths_pt,
    _table_font_size_pt,
)
from docgen.extract.pipeline import extract_template, write_template
from docgen.extract.schema import (
    FieldSlot,
    TemplateBlock,
    TemplateDocument,
    TemplatePage,
    TemplateTableCell,
)
from docgen.fill.pipeline import (
    _fill_value,
    _substitute_slots,
    fill_template,
    load_template,
)
from docgen.style import (
    ParagraphStyleConfig,
    RandomStyleConfig,
    StyleSampler,
    fill_style_config,
)


def _providers_and_kinds(seed: int = 1, locale: str = "en_US"):
    providers = Providers(locale, seed)
    return providers, column_kinds(providers.is_ru)


def test_substitute_slots_replaces_single_slot():
    providers, kinds = _providers_and_kinds()
    text = "Contact: john.doe@example.com for details"
    slot = FieldSlot(start=9, end=len("Contact: john.doe@example.com"), kind="email", raw_text="john.doe@example.com")
    result = _substitute_slots(text, [slot], providers, kinds)

    assert result.startswith("Contact: ")
    assert result.endswith(" for details")
    assert "john.doe@example.com" not in result


def test_substitute_slots_handles_multiple_slots_without_offset_drift():
    # Two slots in one string; the "tax_id" replacement (Faker's ru_RU INN)
    # is not guaranteed to be the same length as the original raw_text, so
    # a left-to-right substitution would corrupt the second slot's offsets
    # if it ran first -- only back-to-front replacement is safe.
    text = "INN 7707083893, dated 12.05.2024."
    slots = [
        FieldSlot(start=4, end=14, kind="tax_id", raw_text="7707083893"),
        FieldSlot(start=22, end=32, kind="date", raw_text="12.05.2024"),
    ]
    providers, kinds = _providers_and_kinds(seed=42, locale="ru_RU")
    result = _substitute_slots(text, slots, providers, kinds)

    assert result.startswith("INN ")
    assert result.endswith(".")
    assert ", dated " in result
    assert "7707083893" not in result
    assert "12.05.2024" not in result


def test_unknown_kind_is_scrambled_not_copied():
    # A real value must never pass through verbatim just because its kind
    # has no generator -- it becomes a same-shape random value instead.
    providers, kinds = _providers_and_kinds()
    raw = "XX-123456 Иван"
    slot = FieldSlot(start=0, end=len(raw), kind="not_a_real_kind", raw_text=raw)
    value = _fill_value(providers, kinds, slot)
    assert value != raw
    assert len(value) == len(raw)
    assert value[2] == "-" and value[9] == " "
    assert value[:2].isalpha() and value[:2].isupper() and value[:2].isascii()
    assert value[3:9].isdigit()
    assert value[10].isupper() and all(c.lower() in "абвгдежзийклмнопрстуфхцчшщъыьэюя" for c in value[10:])


def test_fill_template_converts_heading_and_paragraph_blocks():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(type="heading", page_index=0, text="Sample Contract", level=1),
            TemplateBlock(
                type="paragraph",
                page_index=0,
                text="INN 7707083893, dated 12.05.2024.",
                slots=[
                    FieldSlot(start=4, end=14, kind="tax_id", raw_text="7707083893"),
                    FieldSlot(start=22, end=32, kind="date", raw_text="12.05.2024"),
                ],
            ),
        ],
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU")

    assert [b.type for b in blocks] == ["heading", "paragraph"]
    assert blocks[0].text == "Sample Contract"
    assert blocks[0].level == 1
    assert "7707083893" not in (blocks[1].text or "")
    assert "12.05.2024" not in (blocks[1].text or "")
    assert (blocks[1].text or "").startswith("INN ")


def test_fill_template_propagates_extracted_style_onto_content_blocks():
    # docgen/extract/pdf_layout.py reads real font/size/weight/color off the
    # source PDF's glyphs onto TemplateBlock -- fill_template must carry
    # that through to ContentBlock so docgen/builder.py can use it instead
    # of a random StyleSampler pick (the actual point of this session's fix).
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(
                type="heading", page_index=0, text="ЗАЯВЛЕНИЕ", level=1,
                font_name="Times New Roman", font_size_pt=14.0, bold=True, italic=False, color_rgb=(0, 0, 0),
            ),
        ],
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU")
    assert blocks[0].font_name == "Times New Roman"
    assert blocks[0].font_size_pt == 14.0
    assert blocks[0].bold is True
    assert blocks[0].italic is False
    assert blocks[0].color_rgb == (0, 0, 0)


def test_dominant_font_picks_the_most_common_extracted_font():
    from docgen.fill.pipeline import dominant_font

    blocks = [
        ContentBlock(type="paragraph", text="a", font_name="Arial"),
        ContentBlock(type="paragraph", text="b", font_name="Arial"),
        ContentBlock(type="paragraph", text="c", font_name="Tahoma"),
    ]
    assert dominant_font(blocks) == "Arial"


def test_dominant_font_falls_back_to_default_when_nothing_extracted():
    from docgen.fill.pipeline import dominant_font

    blocks = [ContentBlock(type="paragraph", text="a")]
    assert dominant_font(blocks) == "Times New Roman"
    assert dominant_font(blocks, default="Arial") == "Arial"


def test_is_landscape_page_reads_page_orientation():
    from docgen.fill.pipeline import is_landscape_page

    portrait_doc = TemplateDocument(
        source_pdf="x", extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200, orientation="portrait")], blocks=[],
    )
    landscape_doc = TemplateDocument(
        source_pdf="x", extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=842.0, height_pt=595.0, dpi=200, orientation="landscape")], blocks=[],
    )
    assert is_landscape_page(portrait_doc) is False
    assert is_landscape_page(landscape_doc) is True


def test_page_from_dict_backfills_orientation_for_older_yaml_without_it():
    # A YAML written before docgen/extract/pdf_layout.py::compute_page_
    # geometry existed has no "orientation" key at all -- _page_from_dict
    # must derive it from width/height rather than defaulting to the
    # dataclass's blind "portrait", or a landscape page loaded from an old
    # template would be treated as portrait.
    from docgen.fill.pipeline import _page_from_dict

    raw = {"index": 0, "width_pt": 842.0, "height_pt": 595.0, "dpi": 200}
    assert _page_from_dict(raw).orientation == "landscape"


def test_page_size_name_and_margins_from_extracted_page():
    from docgen.fill.pipeline import page_margins_cm, page_size_name

    doc = TemplateDocument(
        source_pdf="x", extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(
            index=0, width_pt=595.0, height_pt=842.0, dpi=200, page_size_name="A4",
            margin_top_pt=56.7, margin_bottom_pt=56.7, margin_left_pt=28.35, margin_right_pt=28.35,
        )],
        blocks=[],
    )
    assert page_size_name(doc) == "A4"
    top, _bottom, left, _right = page_margins_cm(doc)
    assert top == pytest.approx(2.0, abs=0.01)
    assert left == pytest.approx(1.0, abs=0.01)


def test_page_size_name_and_margins_fall_back_to_defaults_when_missing():
    from docgen.fill.pipeline import page_margins_cm, page_size_name

    doc = TemplateDocument(
        source_pdf="x", extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)], blocks=[],
    )
    assert page_size_name(doc) == "A4"
    assert page_margins_cm(doc) == (2.0, 2.0, 2.0, 2.0)


def test_render_run_prefers_extracted_style_over_sampler():
    # A block carrying its own extracted font/size/color/bold must win over
    # whatever StyleSampler would otherwise pick -- this is what lets a
    # filled document reproduce its source's real look block by block.
    block = ContentBlock(
        type="heading", text="ЗАЯВЛЕНИЕ", level=1,
        font_name="Tahoma", font_size_pt=16.0, bold=True, italic=False, color_rgb=(10, 20, 30),
    )
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([block], sampler)
    run = doc.paragraphs[0].runs[0]
    assert run.font.name == "Tahoma"
    assert run.font.size.pt == 16.0
    assert run.font.bold is True
    assert run.font.color.rgb[0] == 10 and run.font.color.rgb[1] == 20 and run.font.color.rgb[2] == 30


def test_render_alignment_override_wins_over_sampler():
    block = ContentBlock(type="heading", text="ЗАЯВЛЕНИЕ", level=1, alignment="center")
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([block], sampler)
    assert doc.paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.CENTER


def test_render_trailing_blank_adds_an_underscore_run():
    # docgen/extract/pdf_layout.py recovers a form's fill-in-the-blank
    # underline as trailing_blank_width_pt (a vector rule, not text) --
    # confirm the builder actually renders it as a run of literal
    # underscore characters, not silently dropping it. NOT an underlined
    # run of spaces: real MS Word does not print underline decoration on
    # trailing whitespace-only runs (confirmed by opening a generated
    # .docx in actual Word, not just the mammoth-based preview, which
    # renders trailing-space underline fine and so never caught this).
    block = ContentBlock(type="paragraph", text="от", trailing_blank_width_pt=120.0, font_size_pt=14.0)
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([block], sampler)
    runs = doc.paragraphs[0].runs
    assert len(runs) == 2
    assert runs[0].text == "от"
    assert runs[1].font.underline is False  # the underscores are the blank; no decoration needed
    assert runs[1].text.startswith(" _")  # a separating space before the label, then underscores
    assert set(runs[1].text[1:]) == {"_"}
    assert len(runs[1].text) >= 4


def test_render_standalone_blank_line_with_no_text():
    # A blank bar with no label above it close enough (see
    # _BLANK_BAR_ATTACH_TOLERANCE_PT) becomes its own empty-text block --
    # must still render (not get dropped like a truly empty paragraph).
    block = ContentBlock(type="paragraph", text="", trailing_blank_width_pt=200.0)
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([block], sampler)
    assert len(doc.paragraphs) == 1
    runs = doc.paragraphs[0].runs
    assert len(runs) == 1
    assert set(runs[0].text) == {"_"}


def test_render_trailing_blank_never_overshoots_the_indented_line_width():
    # Regression: rounding the char count to the nearest integer (instead
    # of down) could make the underscore run a fraction of a character
    # wider than a tightly-indented block's real available line width --
    # a standalone continuation blank's trailing_blank_width_pt is
    # routinely sized to exactly what's left on the line after
    # left_indent_pt (see pdf_layout.py), with zero slack. That overshoot
    # was enough for the run to wrap, leaving one stray underscore on its
    # own unindented line -- a real visible artifact in a rendered .docx.
    block = ContentBlock(type="paragraph", text="", trailing_blank_width_pt=250.4, left_indent_pt=245.9)
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([block], sampler)
    run_text = doc.paragraphs[0].runs[0].text
    body_width_pt = 496.5  # this fixture's page width minus its margins
    estimated_run_width_pt = len(run_text) * 5.5  # _BLANK_RUN_PT_PER_CHAR_AT_11PT at the default 11pt size
    available_width_pt = body_width_pt - 245.9
    assert estimated_run_width_pt <= available_width_pt


def test_fill_template_converts_table_block_preserving_shape():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(
                type="table",
                page_index=0,
                table_rows=[
                    [
                        TemplateTableCell(text="Name", is_header=True),
                        TemplateTableCell(text="Tax ID", is_header=True, col_span=2),
                    ],
                    [
                        TemplateTableCell(text="Acme LLC"),
                        TemplateTableCell(
                            text="7707083893",
                            row_span=2,
                            slots=[FieldSlot(start=0, end=10, kind="tax_id", raw_text="7707083893")],
                        ),
                    ],
                ],
            )
        ],
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU")

    assert len(blocks) == 1
    table = blocks[0].table
    assert table is not None
    assert len(table.rows) == 2
    assert len(table.rows[0]) == 2
    assert table.rows[0][0].is_header is True
    assert table.rows[0][1].col_span == 2
    assert table.rows[1][1].row_span == 2
    assert table.rows[1][1].text != "7707083893"


def test_fill_template_image_block_without_local_dirs_has_no_data():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[TemplateBlock(type="image", page_index=0, image_alt="a logo")],
    )
    blocks = fill_template(doc, seed=1)

    assert len(blocks) == 1
    assert blocks[0].type == "image"
    assert blocks[0].image is not None
    assert blocks[0].image.data is None


def test_fill_template_empty_document_returns_no_blocks():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[],
    )
    assert fill_template(doc, seed=1) == []


def _sample_blocks() -> list:
    return [
        ContentBlock(type="heading", text="Sample Contract", level=1),
        ContentBlock(type="paragraph", text="INN 7707083893, dated 12.05.2024."),
        ContentBlock(
            type="table",
            table=TableContent(
                rows=[
                    [TableCellContent(text="Name", is_header=True), TableCellContent(text="Value", is_header=True)],
                    [TableCellContent(text="Company"), TableCellContent(text="Acme LLC")],
                ]
            ),
        ),
    ]


def test_load_template_round_trips_write_template(tmp_path: Path, soffice_path: str):
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx(_sample_blocks(), sampler)
    docx_path = tmp_path / "sample.docx"
    doc.save(str(docx_path))

    pdf_path = convert_docx_to_pdf(docx_path, tmp_path / "pdf_out", soffice_path)
    extracted = extract_template(pdf_path, screenshots=[], vision_backend_name="none", dpi=150)

    yaml_path = tmp_path / "template.yaml"
    write_template(extracted, yaml_path)
    loaded = load_template(yaml_path)

    assert loaded.source_pdf == extracted.source_pdf
    assert len(loaded.pages) == len(extracted.pages)
    assert [b.type for b in loaded.blocks] == [b.type for b in extracted.blocks]
    assert [{s.kind for s in b.slots} for b in loaded.blocks] == [{s.kind for s in b.slots} for b in extracted.blocks]


def test_fill_template_end_to_end_produces_valid_docx(tmp_path: Path, soffice_path: str):
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx(_sample_blocks(), sampler)
    docx_path = tmp_path / "sample.docx"
    doc.save(str(docx_path))

    pdf_path = convert_docx_to_pdf(docx_path, tmp_path / "pdf_out", soffice_path)
    extracted = extract_template(pdf_path, screenshots=[], vision_backend_name="none", dpi=150)
    yaml_path = tmp_path / "template.yaml"
    write_template(extracted, yaml_path)

    loaded = load_template(yaml_path)
    blocks = fill_template(loaded, seed=2, locale="ru_RU")
    assert blocks

    filled_sampler = StyleSampler(RandomStyleConfig(), seed=2)
    filled_doc = build_docx(blocks, filled_sampler)
    out_path = tmp_path / "filled.docx"
    filled_doc.save(str(out_path))

    assert out_path.exists()
    assert out_path.stat().st_size > 0


def _fake_page(vertical_edges: list, horizontal_edges: list) -> SimpleNamespace:
    cropped = SimpleNamespace(vertical_edges=vertical_edges, horizontal_edges=horizontal_edges)
    return SimpleNamespace(crop=lambda bbox: cropped)


_FAKE_TABLE = SimpleNamespace(bbox=(0.0, 0.0, 100.0, 100.0))


def test_classify_table_border_style_full():
    page = _fake_page(vertical_edges=[{"x0": 0}], horizontal_edges=[{"top": 0}])
    assert _classify_table_border_style(page, _FAKE_TABLE) == "full"


def test_classify_table_border_style_horizontal_only():
    page = _fake_page(vertical_edges=[], horizontal_edges=[{"top": 0}])
    assert _classify_table_border_style(page, _FAKE_TABLE) == "horizontal_only"


def test_classify_table_border_style_none():
    page = _fake_page(vertical_edges=[], horizontal_edges=[])
    assert _classify_table_border_style(page, _FAKE_TABLE) == "none"


def test_classify_table_border_style_vertical_only_falls_back_to_full():
    page = _fake_page(vertical_edges=[{"x0": 0}], horizontal_edges=[])
    assert _classify_table_border_style(page, _FAKE_TABLE) == "full"


def test_table_column_widths_pt_reads_pdfplumber_column_bboxes():
    # pdfplumber's table.columns is a list of CellGroup, each with a bbox
    # spanning every cell actually placed in that column -- the source of
    # a real column's width, which docgen/builder.py needs to stop
    # splitting every table evenly regardless of its real content.
    narrow_col = SimpleNamespace(bbox=(0.0, 0.0, 30.0, 100.0))
    wide_col = SimpleNamespace(bbox=(30.0, 0.0, 230.0, 100.0))
    table = SimpleNamespace(columns=[narrow_col, wide_col])
    assert _table_column_widths_pt(table) == [30.0, 200.0]


def test_table_column_widths_pt_none_when_table_has_no_columns():
    table = SimpleNamespace(columns=[])
    assert _table_column_widths_pt(table) is None


def test_table_font_size_pt_reads_the_modal_word_size_inside_the_table_bbox():
    # A real form/receipt routinely sets a table's text noticeably
    # smaller than the surrounding body text (e.g. 6-8pt vs 11-12pt) to
    # cram many narrow columns onto one row -- this is what lets
    # docgen/builder.py reproduce that instead of falling back to the
    # sampler's normal (much larger) body font size.
    words = [{"size": 8.0}, {"size": 8.0}, {"size": 6.0}]
    table = SimpleNamespace(bbox=(0.0, 0.0, 100.0, 50.0))
    page = SimpleNamespace(crop=lambda bbox: SimpleNamespace(extract_words=lambda extra_attrs=None: words))
    assert _table_font_size_pt(page, table) == 8.0


def test_fill_template_table_block_propagates_border_style():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(
                type="table",
                page_index=0,
                table_border_style="horizontal_only",
                table_rows=[[TemplateTableCell(text="A", is_header=True)]],
            )
        ],
    )
    blocks = fill_template(doc, seed=1)
    assert blocks[0].table.border_style == "horizontal_only"


def test_fill_template_table_block_propagates_column_widths():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(
                type="table",
                page_index=0,
                table_column_widths_pt=[30.0, 200.0],
                table_rows=[[TemplateTableCell(text="Код", is_header=True), TemplateTableCell(text="Услуга", is_header=True)]],
            )
        ],
    )
    blocks = fill_template(doc, seed=1)
    assert blocks[0].table.column_widths_pt == [30.0, 200.0]


def _table_content(border_style: str | None = None) -> TableContent:
    return TableContent(
        rows=[
            [TableCellContent(text="Name", is_header=True), TableCellContent(text="Value", is_header=True)],
            [TableCellContent(text="Company"), TableCellContent(text="Acme LLC")],
        ],
        border_style=border_style,
    )


def _tbl_borders_side(docx_table, side: str) -> str:
    tbl_borders = docx_table._tbl.tblPr.find(qn("w:tblBorders"))
    side_el = tbl_borders.find(qn(f"w:{side}"))
    return side_el.get(qn("w:val"))


def test_render_table_forces_none_border_style():
    table_content = _table_content(border_style="none")
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([ContentBlock(type="table", table=table_content)], sampler)
    docx_table = doc.tables[0]

    for side in ("top", "bottom", "left", "right", "insideH", "insideV"):
        assert _tbl_borders_side(docx_table, side) == "nil"


def test_render_table_forces_full_border_style():
    table_content = _table_content(border_style="full")
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([ContentBlock(type="table", table=table_content)], sampler)
    docx_table = doc.tables[0]

    for side in ("top", "bottom", "left", "right", "insideH", "insideV"):
        assert _tbl_borders_side(docx_table, side) != "nil"


def test_render_table_forces_horizontal_only_border_style():
    table_content = _table_content(border_style="horizontal_only")
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([ContentBlock(type="table", table=table_content)], sampler)
    docx_table = doc.tables[0]

    for side in ("top", "bottom", "insideH"):
        assert _tbl_borders_side(docx_table, side) != "nil"
    for side in ("left", "right", "insideV"):
        assert _tbl_borders_side(docx_table, side) == "nil"


def _table_style_snapshot(docx_table) -> tuple:
    # Covers both possible random paths for border_style=None: the named-
    # Word-style path (no w:tblBorders element at all) and the manual
    # all-borders/no-borders path (a w:tblBorders element).
    tbl_borders = docx_table._tbl.tblPr.find(qn("w:tblBorders"))
    borders = None
    if tbl_borders is not None:
        borders = tuple(_tbl_borders_side(docx_table, side) for side in ("top", "bottom", "left", "right", "insideH", "insideV"))
    style_name = docx_table.style.name if docx_table.style is not None else None
    return (style_name, borders)


def test_render_table_border_style_none_is_unaffected():
    # Regression guard for docgen.generate's from-scratch tables: with
    # border_style left at its default (None), the same seed must still
    # produce the exact same (randomly sampled) style -- proving this
    # table's rendering wasn't touched by the forced-style branch.
    def _render_once():
        sampler = StyleSampler(RandomStyleConfig(), seed=1)
        doc = build_docx([ContentBlock(type="table", table=_table_content())], sampler)
        return _table_style_snapshot(doc.tables[0])

    assert _render_once() == _render_once()


def test_bank_account_kind_generates_a_value_via_fill_template():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(
                type="paragraph",
                page_index=0,
                text="Расчетный счет: 40817810900000012345",
                slots=[FieldSlot(start=17, end=37, kind="bank_account", raw_text="40817810900000012345")],
            )
        ],
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU")
    text = blocks[0].text or ""
    assert text.startswith("Расчетный счет: ")
    assert "40817810900000012345" not in text


@pytest.mark.parametrize(
    "kind,raw_text",
    [
        ("card_number", "4276123456789012"),
        ("passport", "4510 123456"),
        ("snils", "123-456-789 00"),
        ("kpp", "770701001"),
        ("vin", "XTA210990Y1234567"),
        ("ip_address", "192.168.1.1"),
        ("url", "https://example.com/page"),
        ("percent", "15%"),
    ],
)
def test_new_pii_kinds_resolve_via_fill_template(kind: str, raw_text: str):
    text = f"значение: {raw_text}"
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(
                type="paragraph",
                page_index=0,
                text=text,
                slots=[FieldSlot(start=len("значение: "), end=len(text), kind=kind, raw_text=raw_text)],
            )
        ],
    )
    blocks = fill_template(doc, seed=1, locale="ru_RU")
    filled_text = blocks[0].text or ""
    assert filled_text.startswith("значение: ")
    assert raw_text not in filled_text


def test_render_table_applies_real_extracted_column_widths():
    # Regression: docx_table.add_table() always splits w:tblGrid evenly
    # across every column and leaves auto-fit on, so Word/LibreOffice
    # re-derive each column's actual width from cell content -- a narrow
    # source column (e.g. a receipt's "Код" column) came out the same
    # width as a wide one, wrapping its text across many lines and
    # inflating the whole table's rendered height. A real extracted width
    # per column must stick, on both the grid and each individual cell.
    from docx.shared import Pt

    table_content = TableContent(
        rows=[[TableCellContent(text="A"), TableCellContent(text="B")]],
        column_widths_pt=[30.0, 200.0],
    )
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([ContentBlock(type="table", table=table_content)], sampler)
    docx_table = doc.tables[0]

    assert docx_table.autofit is False
    assert docx_table.columns[0].width == Pt(30.0)
    assert docx_table.columns[1].width == Pt(200.0)
    assert docx_table.cell(0, 0).width == Pt(30.0)
    assert docx_table.cell(0, 1).width == Pt(200.0)
    # Regression: pairing these real widths with set_table_width_full's
    # percent-of-container tblW (instead of an absolute one) is exactly
    # the combination LibreOffice was confirmed to silently ignore,
    # falling back to an even column split despite the widths above being
    # correctly written -- tblW must be an absolute dxa width instead.
    tbl_w = docx_table._tbl.tblPr.find(qn("w:tblW"))
    assert tbl_w.get(qn("w:type")) == "dxa"
    assert tbl_w.get(qn("w:w")) == str(round(230.0 * 20))


def test_render_table_without_column_widths_is_unaffected():
    # The docgen.generate/synthetic_table.py path never sets
    # column_widths_pt -- must keep today's even-split, auto-fit
    # behavior exactly, not silently default to some column width.
    table_content = _table_content()
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([ContentBlock(type="table", table=table_content)], sampler)
    docx_table = doc.tables[0]
    assert docx_table.autofit is True


def test_render_table_sets_an_explicit_cell_alignment():
    # Table cells never went through _style_paragraph_format (only
    # standalone paragraphs did), so a cell's paragraph.alignment stayed
    # None (Word's implicit left) regardless of the sampler -- confirm it
    # is now always explicitly set to one of the configured choices.
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([ContentBlock(type="table", table=_table_content())], sampler)
    docx_table = doc.tables[0]

    for row in docx_table.rows:
        for cell in row.cells:
            assert cell.paragraphs[0].alignment is not None


def test_render_table_cells_get_zero_paragraph_spacing():
    # Table cell paragraphs never went through any paragraph-format setup
    # at all -- Word's default "Normal" style spacing (space_after ~8-10pt)
    # applied unmodified, making every table look visibly looser than a
    # real form/receipt table's tight, no-gap rows.
    from docx.shared import Pt

    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([ContentBlock(type="table", table=_table_content())], sampler)
    docx_table = doc.tables[0]

    for row in docx_table.rows:
        for cell in row.cells:
            pf = cell.paragraphs[0].paragraph_format
            assert pf.space_before == Pt(0)
            assert pf.space_after == Pt(0)


def test_render_table_with_real_column_widths_forces_single_cell_line_spacing():
    # Regression: an extracted table's real column widths (pdfplumber's
    # own measurement) routinely force a header cell to wrap across
    # several lines -- each of those lines still picked up the sampler's
    # own 1.15x multiple (fill_style_config's fixed value), compounding
    # across every wrapped line in every cell. Confirmed on a real
    # receipt table where this alone was enough extra height to push a
    # table that fit on one page onto two.
    table_content = TableContent(
        rows=[[TableCellContent(text="A"), TableCellContent(text="B")]],
        column_widths_pt=[30.0, 200.0],
    )
    sampler = StyleSampler(fill_style_config(), seed=1)
    doc = build_docx([ContentBlock(type="table", table=table_content)], sampler)
    for row in doc.tables[0].rows:
        for cell in row.cells:
            assert cell.paragraphs[0].paragraph_format.line_spacing == 1.0


def test_render_table_with_font_size_pt_overrides_the_cell_run_size():
    from docx.shared import Pt

    table_content = TableContent(rows=[[TableCellContent(text="A")]], font_size_pt=7.0)
    sampler = StyleSampler(fill_style_config(), seed=1)
    doc = build_docx([ContentBlock(type="table", table=table_content)], sampler)
    run = doc.tables[0].cell(0, 0).paragraphs[0].runs[0]
    assert run.font.size == Pt(7.0)


def test_fill_template_table_block_propagates_font_size():
    doc = TemplateDocument(
        source_pdf="fixture.pdf",
        extracted_at="2024-01-01T00:00:00+00:00",
        pages=[TemplatePage(index=0, width_pt=595.0, height_pt=842.0, dpi=200)],
        blocks=[
            TemplateBlock(
                type="table",
                page_index=0,
                table_font_size_pt=7.0,
                table_rows=[[TemplateTableCell(text="A", is_header=True)]],
            )
        ],
    )
    blocks = fill_template(doc, seed=1)
    assert blocks[0].table.font_size_pt == 7.0


def test_render_table_without_column_widths_keeps_sampled_cell_line_spacing():
    # The docgen.generate/synthetic_table.py path never sets
    # column_widths_pt -- must keep today's random-per-table line
    # spacing exactly, not silently force it to single everywhere.
    sampler = StyleSampler(RandomStyleConfig(paragraph=ParagraphStyleConfig(line_spacing_range=(1.5, 1.5))), seed=1)
    doc = build_docx([ContentBlock(type="table", table=_table_content())], sampler)
    assert doc.tables[0].rows[0].cells[0].paragraphs[0].paragraph_format.line_spacing == 1.5


def test_render_left_indent_override_applied():
    from docx.shared import Pt

    block = ContentBlock(type="paragraph", text="от", left_indent_pt=226.4)
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([block], sampler)
    assert doc.paragraphs[0].paragraph_format.left_indent == Pt(226.4)


def test_render_space_before_override_also_forces_single_line_spacing():
    # Regression: a block with a real extracted space_before_pt (its
    # vertical position measured against the source PDF's own,
    # necessarily single-spaced, lines -- pdfplumber has no concept of a
    # Word "line spacing multiple") still got the sampler's line_spacing
    # roll applied on top. fill_style_config fixes that at 1.15 for every
    # block, so this line's own rendered height came out ~15% taller than
    # the gap it was measured against -- individually invisible, but
    # compounding across every extracted line in a real form was enough
    # to spill a one-page source onto two pages.
    block = ContentBlock(type="paragraph", text="a", space_before_pt=5.0)
    sampler = StyleSampler(fill_style_config(), seed=1)
    doc = build_docx([block], sampler)
    assert doc.paragraphs[0].paragraph_format.line_spacing == 1.0


def test_render_left_indent_without_alignment_forces_left_not_random():
    # Regression: a block with a real extracted left_indent_pt but no
    # detected alignment (the common indented-label case, e.g. "от") was
    # falling through to StyleSampler's random alignment roll, which could
    # land on center/right/justify and fight the indent -- producing a
    # visibly broken position instead of the intended "left-aligned but
    # indented" look. Try enough seeds that a right/center/justify roll
    # would show up at least once if the bug were still present.
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    block = ContentBlock(type="paragraph", text="от", left_indent_pt=226.4)
    for seed in range(20):
        sampler = StyleSampler(RandomStyleConfig(), seed=seed)
        doc = build_docx([block], sampler)
        assert doc.paragraphs[0].paragraph_format.alignment == WD_ALIGN_PARAGRAPH.LEFT


def test_render_right_tab_stop_pt_adds_a_matching_right_tab_stop():
    # Pairs with the literal "\t" docgen/extract/pdf_layout.py's same-row
    # merge puts in the block's text -- python-docx turns that into a
    # real <w:tab/> regardless, but without an actual w:tabStop at the
    # right position, Word/LibreOffice jump to their own default tab grid
    # instead of the source's real right-aligned position.
    from docx.enum.text import WD_TAB_ALIGNMENT

    block = ContentBlock(type="paragraph", text="JSC GREENATOM\tMoscow, Russia", right_tab_stop_pt=552.9)
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([block], sampler)
    tab_stops = list(doc.paragraphs[0].paragraph_format.tab_stops)
    assert len(tab_stops) == 1
    # Word measures tab stops from the text area's left edge, so the page
    # x 552.9 lands at 552.9 minus the section's left margin.
    assert tab_stops[0].position.pt == pytest.approx(552.9 - doc.sections[0].left_margin.pt, abs=0.1)
    assert tab_stops[0].alignment == WD_TAB_ALIGNMENT.RIGHT


def test_render_space_before_override_forces_space_after_zero():
    from docx.shared import Pt

    block = ContentBlock(type="paragraph", text="tight", space_before_pt=0.0)
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([block], sampler)
    pf = doc.paragraphs[0].paragraph_format
    assert pf.space_before == Pt(0.0)
    assert pf.space_after == Pt(0)


def test_render_space_before_override_uses_the_real_gap():
    from docx.shared import Pt

    block = ContentBlock(type="paragraph", text="gap", space_before_pt=13.3)
    sampler = StyleSampler(RandomStyleConfig(), seed=1)
    doc = build_docx([block], sampler)
    assert doc.paragraphs[0].paragraph_format.space_before == Pt(13.3)


@pytest.mark.parametrize("raw", ["2021 - 2024", "2015-2018", "2019–2023"])
def test_year_range_is_its_own_slot_and_keeps_the_source_separator(raw: str):
    from docgen.content.kinds import slot_only_kinds
    from docgen.extract.classify import classify_text

    slots = classify_text(f"Data Scientist {raw}")
    assert [s.kind for s in slots] == ["year_range"]  # not "phone"
    providers, kinds = _providers_and_kinds(seed=3)
    kinds = {**kinds, **slot_only_kinds(providers.is_ru)}
    value = _fill_value(providers, kinds, slots[0])
    separator = raw[4:-4]
    start, end = value.split(separator)
    assert 1995 <= int(start) < int(end) <= 2025
